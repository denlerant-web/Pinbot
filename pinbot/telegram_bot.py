"""Telegram bot for Denis: stats, pause/resume, pins per day, A/B test, adding Pinterest accounts, error alerts.

The primary login uses the claim code. One additional Telegram ID can manage the same workspace.
"""
import datetime as dt
import hmac
import secrets
from zoneinfo import ZoneInfo
import json
import logging
import re
import threading
import time

import httpx

from . import db, crm
from .settings import dry_run, env, load_config

log = logging.getLogger("pinbot.tg")
API = "https://api.telegram.org/bot{token}/{method}"

B_STATS, B_PAUSE, B_RESUME = "📊 Статистика", "⏸ Пауза", "▶️ Запуск"
B_LIMIT, B_ADD, B_AB, B_DASH = "🔢 Пинов в день", "➕ Аккаунт", "🎨 A/B-тест", "🔗 Дашборд"
B_VIDEO = "🎬 Видео-каналы"
B_HOME, B_CANCEL, B_PLAN, B_HELP = "🏠 Обзор", "Отмена", "🗓 Расписание", "💬 Помощь"
B_SETTINGS, B_POSTS = "⚙️ Настройки", "📌 Пины"
_waiting: dict[str, str] = {}
_pending: dict[str, tuple] = {}


B_PIN, B_PARTNERS, B_TRENDS = "📌 Pinterest", "👥 Партнёры", "🔥 Тренды"
B_APP, B_MAIN = "📱 Миниапп", "🏠 Главное меню"


def main_button():
    return {"text": B_MAIN, "callback_data": "ui:home"}


def mini_button(text, tab=""):
    url = dashboard_url()
    if not url.startswith("https://"):
        return {"text": text, "callback_data": "ui:app"}
    return {"text": text, "web_app": {"url": url + ("?tab=" + tab if tab else "")}}


def _main_rows():
    return [[{"text": B_PIN, "callback_data":"ui:pinterest"},
             {"text": B_PARTNERS, "callback_data":"crm:home"}],
            [{"text": B_TRENDS, "callback_data":"ui:trends"}, mini_button(B_APP)],
            [main_button()]]


def _keyboard(chat):
    if chat in _waiting:
        return _inline([(B_CANCEL, "ui:cancel"), (B_MAIN, "ui:home")])
    return {"inline_keyboard": [[main_button()]]}


def _screen(chat, message_id, text, rows, **extra):
    if message_id and len(text) < 3900:
        try:
            return _call("editMessageText", chat_id=chat, message_id=message_id, text=text,
                         reply_markup={"inline_keyboard": rows}, **extra)
        except RuntimeError as exc:
            if "message is not modified" in str(exc):
                return
    return send(text, chat, reply_markup={"inline_keyboard":rows}, **extra)


def _home(chat, message_id=None):
    # Telegram keeps old reply keyboards until a message explicitly removes them.
    if db.get_state("tg_inline_menu:"+chat) != chat:
        send("Теперь разделы под сообщением. Чтобы вернуться сюда, отправь /menu.", chat,
             reply_markup={"remove_keyboard": True}, disable_notification=True)
        if not db.get_state("tg_send_error"):
            db.set_state("tg_inline_menu:"+chat, chat)
    from . import trends
    with crm.database() as c:
        people = sum(crm.counts(c, chat))
        due = c.execute("SELECT COUNT(*) FROM crm_contacts WHERE owner=? AND due<?",
                        (workspace(chat), crm.stamp(crm.now().date()+dt.timedelta(days=1),0))).fetchone()[0]
        midnight = dt.datetime.now(_zone()).replace(hour=0,minute=0,second=0,microsecond=0)
        pins = c.execute("SELECT COUNT(*) FROM posts WHERE status='posted' AND created_at>=?",
                         (midnight.timestamp(),)).fetchone()[0]
    clips = trends.summary()["unique_clips"]
    _screen(chat, message_id, f"<b>Джарвис</b>  ·  {midnight:%d.%m}\n\n"
         f"📌 <b>Pinterest</b>   ·   Пинов сегодня  {pins}\n"
         f"👥 <b>Партнёры</b>   ·   {people}   ·   Задач  {due}\n"
         f"🔥 <b>Тренды</b>   ·   Видео  {clips}\n\n"
         "<i>Быстрые команды доступны через /</i>", _main_rows(), parse_mode="HTML")


def _pin_rows():
    paused = db.get_state("paused") == "1"
    switch = (B_RESUME,"ui:resume") if paused else (B_PAUSE,"ui:pause")
    keys = _inline([(B_STATS,"ui:stats"), (B_POSTS,"ui:posts")],
                   [(B_PLAN,"ui:schedule"), switch],
                   [(B_SETTINGS,"ui:settings"), (B_HELP,"ui:help")])["inline_keyboard"]
    return keys + [[_dashboard_button()], [main_button()]]


def _trend_menu(chat, message_id=None):
    keys = [[mini_button("🔥 Видеотренды", "trends")],
            [mini_button("Новые", "fresh"), mini_button("Избранное", "saved")],
            [mini_button("Каналы и уведомления", "settings")],
            [{"text": "Каналы в боте", "callback_data": "ui:videos"}], [main_button()]]
    _screen(chat, message_id, "<b>🔥 Тренды</b>\n\nСравнивай просмотры и рост роликов, сохраняй идеи "
         "и управляй источниками.", keys, parse_mode="HTML")


def _inline(*rows):
    return {"inline_keyboard": [[{"text": text, "callback_data": data} for text, data in row]
                                for row in rows]}


def token() -> str:
    return env("TELEGRAM_BOT_TOKEN").strip()


def _call(method: str, **params):
    r = httpx.post(API.format(token=token(), method=method), json=params, timeout=70)
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError(f"{method}: {data.get('description')}")
    return data["result"]


def owner() -> str:
    """Owner chat id, valid only for the current claim code."""
    raw = db.get_state("tg_owner") or ""
    try:
        o = json.loads(raw)
    except ValueError:
        return ""
    code = env("TG_CLAIM_CODE").strip()
    if not code or not isinstance(o, dict) or o.get("code") != code:
        return ""
    return str(o.get("id") or "")


SECONDARY_ID = "7485879195"


def _bind_workspace(me):
    # Only for this existing bot and its current owner. Do not follow a transfer.
    primary = owner()
    if (primary and me.get("username","").lower() == "ai_helppbot"
            and not db.get_state("tg_shared_workspace")):
        db.set_state("tg_shared_workspace", primary)


def workspace(chat):
    primary = owner()
    if primary and (str(chat) == primary or
            (str(chat) == SECONDARY_ID and db.get_state("tg_shared_workspace") == primary
             and (db.get_state("tg_me") or "").lower() == "ai_helppbot")):
        return primary
    return ""


def send(text: str, chat: str | None = None, **extra) -> None:
    chat = chat or owner()
    if not (token() and chat):
        return
    try:
        markup = extra.pop("reply_markup", None) or _keyboard(chat)
        while text:
            part = text[:3900]
            cut = part.rfind("\n") if len(text) > 3900 else -1
            if cut > 1600:
                part = part[:cut]
            text = text[len(part):].lstrip("\n")
            _call("sendMessage", chat_id=chat, text=part, disable_web_page_preview=True,
                  reply_markup=markup, **extra)
        db.set_state("tg_send_error", "")
    except Exception as exc:
        log.warning("telegram send failed: %s", type(exc).__name__)
        db.set_state("tg_send_error", type(exc).__name__)


def notify(text: str, key: str, every_s: int = 3600) -> None:
    """Alert the owner, at most once per `every_s` for the same key."""
    k = f"tg_notified:{key}"
    if time.time() - float(db.get_state(k) or 0) < every_s:
        return
    db.set_state(k, time.time())
    send(text)


# ---------- texts ----------

def _accounts() -> list[dict]:
    return load_config()["accounts"]


def _zone():
    return ZoneInfo(load_config().get("timezone", "UTC"))


def _mode():
    if db.get_state("paused") == "1":
        return "⏸ Публикации на паузе"
    return "🧪 Пробный режим" if dry_run() else "🟢 Публикации по расписанию"


def _overview(details=False):
    from . import repins
    from .pipeline import daily_limit, night_count
    tz = _zone()
    now = dt.datetime.now(tz)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    lines = ["📌 Pinterest  ·  " + now.strftime("%d.%m"), _mode()]
    accounts = _accounts()
    if not accounts:
        lines.append("\nДобавьте профиль в разделе «Настройки».")
    with db.conn() as c:
        if details:
            repins._table(c)
        for a in accounts:
            name = a["id"]
            done, errs = c.execute(
                "SELECT COUNT(CASE WHEN status='posted' THEN 1 END), "
                "COUNT(CASE WHEN status='error' THEN 1 END) FROM posts WHERE account_id=? AND created_at>=?",
                (name, start)).fetchone()
            last = c.execute("SELECT MAX(created_at) FROM posts WHERE account_id=? AND status='posted'",
                             (name,)).fetchone()[0]
            cap = daily_limit(a) + night_count(a)
            lines += ["", f"👤 {name}", f"Сегодня  {done} из {cap}  ·  Ошибки  {errs}"]
            if last:
                lines.append("Последний пин  " + dt.datetime.fromtimestamp(last, tz).strftime("%d.%m в %H:%M"))
            until = float(db.get_state("cooldown:" + name) or 0)
            if until > now.timestamp():
                lines.append("Пауза аккаунта до " + dt.datetime.fromtimestamp(until, tz).strftime("%d.%m %H:%M"))
            if details:
                channels = a.get("sources") or []
                clause = " AND channel IN (" + ",".join("?" * len(channels)) + ")" if channels else ""
                left = c.execute("SELECT COUNT(*) FROM photos f WHERE NOT EXISTS "
                                 "(SELECT 1 FROM posts p WHERE p.account_id=? AND p.status='posted' AND p.photo_id=f.id)"
                                 + clause, (name, *channels)).fetchone()[0]
                saved, failed = c.execute("SELECT SUM(status='saved'), SUM(status='error') FROM repins "
                                          "WHERE account_id=? AND created_at>=?", (name, start)).fetchone()
                lines.append(f"Фото в запасе  {left}  ·  Репины  {saved or 0}")
                if failed:
                    lines.append(f"Ошибки репинов  {failed}")
    lines += ["", f"Время  ·  {tz.key}"]
    return "\n".join(lines)


def _schedule():
    from .pipeline import daily_limit, night_count
    lines = [f"🗓 Расписание  ·  {_zone().key}", _mode()]
    for a in _accounts():
        lines.extend(["", a["id"]])
        window = a.get("window")
        if not window:
            lines.append("Время не задано")
            continue
        lines.append(" – ".join(window) + f"  ·  до {daily_limit(a)}")
        if night_count(a):
            hours = a["night"].get("window", ["00:00","08:00"])
            lines.append(" – ".join(hours) + f"  ·  до {night_count(a)} ночью")
    return "\n".join(lines)


def stats_text() -> str:
    from . import stats
    lines = [_overview(details=True)]
    week = stats.summarize(stats.rows(7))
    if week["pins"]:
        f = stats.fmt
        lines += ["", "📊 Пины за последние 7 дней",
                  f"Показы  {f(week['impressions'])}  ·  Сохранения  {f(week['saves'])}",
                  f"Клики по пинам  {f(week['clicks'])}",
                  f"Переходы по ссылке  {f(week['outbound'])}  ·  CTR {f(week['ctr'], '%')}",
                  f"Есть данные о показах для {week['measured']} из {week['pins']} пинов.",
                  "Суммы накопительные. Прочерк означает, что данных нет."]
    if db.get_state("stats_error"):
        lines.append("⚠️ Часть статистики не обновилась.")
    ab = stats.by("variant", 7)
    if len(ab) > 1:
        from .overlay import HOOKS
        names = {"prompt": "Промпт на фото", "hook": "«Нейрофото»", **{k: f"«{v[1]}»" for k, v in HOOKS.items()}}
        lines += ["", "A/B-тест:"] + [f"  {names.get(v['name'], v['name'])}: {v['pins']} пинов, "
                                       f"показы {stats.fmt(v['impressions'])}, клики {stats.fmt(v['clicks'])}, CTR {stats.fmt(v['ctr'], '%')}" for v in ab]
    fm = stats.by("format", 7)
    if len(fm) > 1:
        lines += ["", "Формат:"] + [f"  {v['name']}: {v['pins']} пинов, показы {stats.fmt(v['impressions'])}, клики {stats.fmt(v['clicks'])}, CTR {stats.fmt(v['ctr'], '%')}"
                                    for v in fm]
    upd = db.get_state("stats_updated")
    if upd:
        try:
            when = dt.datetime.fromtimestamp(float(upd), _zone()).strftime("%d.%m в %H:%M")
        except (ValueError, OverflowError, OSError):
            when = "время неизвестно"
        lines += ["", "Данные Pinterest обновлены  ·  " + when]
    return "\n".join(lines)


def dashboard_url() -> str:
    return f'{env("PUBLIC_BASE_URL").rstrip("/")}/mini'


# ---------- commands ----------

def _set_limit(text: str, chat: str) -> None:
    accs = [a["id"] for a in _accounts()]
    if not accs:
        _waiting.pop(chat, None)
        return send("Сначала подключите аккаунт.", chat)
    m = re.fullmatch(r"\s*(?:(\S+)\s+)?(\d{1,3})\s*", text)
    if not m:
        return send(f"Пример ввода — {accs[0]} 20. Или нажмите «Отмена».", chat)
    acc, n = m.group(1) or (accs[0] if len(accs) == 1 else None), int(m.group(2))
    if acc is None:
        return send(f"Укажите аккаунт и число, например {accs[0]} 80. Аккаунты: {', '.join(accs)}", chat)
    if acc not in accs:
        return send(f"Нет аккаунта {acc}. Есть: {', '.join(accs)}", chat)
    if not 0 <= n <= 200:
        return send("Можно от 0 до 200 пинов в день.", chat)
    from .pipeline import daily_limit, night_count
    a = next(a for a in _accounts() if a["id"] == acc)
    effective = daily_limit({**a, "limit_override": n})
    db.set_state(f"limit:{acc}", n)
    _waiting.pop(chat, None)
    msg = f"✓ {acc}  ·  Дневной лимит сохранён: {n}."
    if effective != n:
        msg += f"\nСейчас действует ограничение до {effective}."
    if night_count(a):
        msg += f"\nОтдельно ночью — до {night_count(a)}."
    send(msg, chat)


def _add_account(text: str, chat: str) -> None:
    name = text.strip().lower()
    if not re.fullmatch(r"[a-z0-9_]{3,30}", name):
        return send("Название латиницей, цифрами или _, от 3 до 30 символов. Например: second_acc", chat)
    if name in [a["id"] for a in _accounts()]:
        return send(f"Аккаунт {name} уже есть.", chat)
    from . import composio_publisher
    link = composio_publisher.connect_link(name)
    if not link or not link.startswith("https://"):
        return send("Не удалось получить ссылку. Повторите ввод или нажмите «Отмена».", chat)
    _waiting.pop(chat, None)
    send(f"1. Войдите в Pinterest под аккаунтом {name}.\n2. Вернитесь и проверьте подключение.", chat,
         reply_markup={"inline_keyboard": [
             [{"text":"Войти в Pinterest", "url":link}],
             [{"text":"Проверить подключение", "callback_data":f"ready:{name}"}]]})


def _finish_add(name: str, chat: str) -> None:
    from . import composio_publisher
    from .pipeline import daily_limit
    if not re.fullmatch(r"[a-z0-9_]{3,30}", name):
        return
    if name in [a["id"] for a in _accounts()]:
        return send(f"{name} уже добавлен.", chat)
    alias = f"pinbot-{name}"
    try:
        # resolve() may fall back to the only active connection, even for an unrelated alias.
        items = composio_publisher.client().connected_accounts.list(
            toolkit_slugs=["pinterest"], statuses=["ACTIVE"]).items
        if not any(item.user_id == alias for item in items):
            return send("Подключение пока не найдено. Завершите вход и повторите проверку.", chat)
    except Exception:
        return send("Composio недоступен. Повторите проверку позже.", chat)
    extra = json.loads(db.get_state("accounts_extra") or "[]")
    extra.append({"id": name, "composio_account": alias, "max_per_day": 15})
    db.set_state("accounts_extra", json.dumps(extra))
    acc = next(a for a in _accounts() if a["id"] == name)
    send(f"✅ {name} подключён. Дневной лимит — до {daily_limit(acc)}.\n"
         f"Источники: {', '.join('@' + ch for ch in acc.get('sources', [])) or 'все каналы'}", chat)


def _ab_enabled():
    return any(w for a in _accounts() for k, w in (a.get("ab_test") or {}).items() if k != "prompt")


def _toggle_ab(chat: str) -> None:
    on = not _ab_enabled()
    db.set_state("ab_hook", "1" if on else "0")
    send("🎨 A/B-тест включён: половина пинов с промптом, половина с надписью «Это фото ИИ» и одним из 4 заголовков. "
         "Итоги в «Статистике» и на дашборде." if on else "A/B-тест выключен: все пины снова с промптом на фото.", chat)


def _video_menu(chat: str) -> None:
    from . import videos
    chs = videos.channels()
    group = db.get_state("video_group_title") if db.get_state("video_group") else ""
    _waiting[chat] = "videos"
    send(("Слежу за каналами:\n" + "\n".join(f"• @{c}" for c in chs) if chs else "Каналов пока нет.")
         + (f"\n\nНовые видео отправляю в группу «{group}»." if group else
            "\n\nГруппа не подключена: добавьте меня в вашу группу, и я буду присылать туда все новые видео.")
         + "\n\nПришлите ссылки на каналы (можно несколько, каждую с новой строки). Чтобы убрать канал, "
           "напишите его с минусом: -имя_канала", chat)


def _video_edit(text: str, chat: str) -> None:
    from . import videos
    chs = {c.lower(): c for c in videos.channels()}
    added, removed, bad = [], [], []
    for part in re.split(r"[\s,]+", text.strip()):
        if not part:
            continue
        name = videos.channel_name(part.lstrip("-"))
        if not name:
            bad.append(part)
        elif part.startswith("-"):
            if name.lower() in chs:
                removed.append(chs.pop(name.lower()))
        elif name.lower() not in chs:
            chs[name.lower()] = name
            added.append(name)
    if added or removed:
        videos.set_channels(list(chs.values()))
    if not bad:
        _waiting.pop(chat, None)
    msg = []
    if added:
        msg.append("Добавил: " + ", ".join("@" + a for a in added) + ". Пришлю 2 последних видео с каждого, "
                   "дальше все новые (проверка каждые 10 минут).")
    if removed:
        msg.append("Убрал: " + ", ".join("@" + r for r in removed))
    if bad:
        msg.append("Не понял: " + ", ".join(bad))
    if not db.get_state("video_group"):
        msg.append("Добавьте меня в группу, куда присылать видео.")
    send("\n".join(msg) or "Ничего не изменилось.", chat)


def _group_added(upd: dict) -> None:
    chat, who = upd.get("chat", {}), str(upd.get("from", {}).get("id", ""))
    status = upd.get("new_chat_member", {}).get("status")
    if chat.get("type") not in ("group", "supergroup") or not who or who != owner():
        return
    if status in ("member", "administrator"):
        db.set_state("video_group", chat["id"]); db.set_state("video_group_title", chat.get("title", ""))
        send(f"Группа «{chat.get('title', '')}» подключена: буду присылать туда новые видео из каналов "
             f"(кнопка «{B_VIDEO}»).")
    elif status in ("left", "kicked") and str(chat["id"]) == str(db.get_state("video_group")):
        db.set_state("video_group", ""); send("Меня убрали из группы, видео больше не отправляю.")


_video_lock = threading.Lock()


def _publish_video(file_id: str, name: str, caption: str, chat: str, accounts: list[dict]) -> None:
    """Download a video Denis sent and publish it as a video pin on every account (one video at a time)."""
    from pathlib import Path
    from . import video_pins
    from .settings import DATA
    with _video_lock:
        try:
            info = _call("getFile", file_id=file_id)
            folder = DATA / "videos"; folder.mkdir(exist_ok=True)
            path = folder / f"{int(time.time())}_{Path(info['file_path']).name}"
            r = httpx.get(f"https://api.telegram.org/file/bot{token()}/{info['file_path']}", timeout=300)
            r.raise_for_status(); path.write_bytes(r.content)
        except Exception:
            return send(f"Не удалось скачать «{name}». Проверьте размер файла (до 20 МБ).",
                        chat)
        lines = []
        for acc in accounts:
            try:
                pin = video_pins.publish(acc, path, caption)
                lines.append(f"✅ {acc['id']}: https://www.pinterest.com/pin/{pin}/")
            except Exception:
                lines.append(f"❌ {acc['id']} · проверьте доску перед повтором")
        if any(line.startswith("✅") for line in lines):
            try:
                from . import trends
                signature = trends.sample(r.content[trends.START:trends.END])
                if signature:
                    with db.conn() as c:
                        trends.setup(c)
                        c.execute("UPDATE clips SET used=1 WHERE fingerprint=?", (signature,))
            except Exception:
                log.warning("Could not match published clip")
        send(f"🎬 «{name}»\n" + "\n".join(lines), chat)


def diagnostics() -> dict:
    chat = owner()
    return {"menu_version": 4, "mini_menu": db.get_state("tg_app_menu"),
            "profile_app": db.get_state("tg_profile_app"), "mini_crm": True,
            "secondary_enabled": bool(workspace(SECONDARY_ID)),
            "crm_enabled": True, "crm_error": db.get_state("crm_error"), "commands": db.get_state("tg_crm_commands"), "buttons": [[b["text"] for b in row] for row in _main_rows()],
            "awaiting_input": _waiting.get(chat), "send_error": db.get_state("tg_send_error"),
            "handler_error": db.get_state("tg_handler_error")}


def _dashboard_button():
    if not dashboard_url().startswith("https://"):
        return {"text": B_DASH, "callback_data": "ui:dashboard"}
    return mini_button("📈 Аналитика Pinterest", "analytics")


def _settings(chat: str, message_id=None) -> None:
    switch = ("Выключить A/B", "ui:ab_off") if _ab_enabled() else ("Включить A/B", "ui:ab_on")
    markup = _inline([(B_LIMIT, "ui:limit"), (B_ADD, "ui:add")],
                     [switch], [(B_PIN, "ui:pinterest"), (B_MAIN, "ui:home")])
    markup["inline_keyboard"].insert(0, [_dashboard_button()])
    _screen(chat, message_id, "⚙️ Pinterest · Настройки\n\nЛимит задаётся для каждого аккаунта отдельно. "
         "A/B-тест меняет оформление пинов для всех аккаунтов.", markup["inline_keyboard"])


def _video_prompt(vid, msg, chat):
    if dry_run():
        return send("Пробный режим. Видео не отправлено в Pinterest.", chat)
    if vid.get("file_size", 0) > 20 * 1024 * 1024:
        return send("Видео больше 20 МБ. Пришлите файл меньшего размера.", chat)
    targets = tuple(a["id"] for a in _accounts())
    if not targets:
        return send("Сначала подключите аккаунт Pinterest.", chat)
    name = vid.get("file_name") or f"Видео · {vid.get('duration', 0)} с"
    caption = msg.get("caption") or ""
    nonce = secrets.token_hex(8)
    _pending[chat] = (nonce, time.monotonic(), targets, vid["file_id"], name, caption)
    send(f"🎬 {name}\n{caption[:400]}\n\nОпубликовать сейчас?\n"
         f"Аккаунты · {', '.join(targets)}\nРучная отправка не зависит от паузы расписания.\n"
         "Подтверждение действует 10 минут.", chat,
         reply_markup=_inline([("Опубликовать", "post:"+nonce), (B_CANCEL, "cancel:"+nonce)]))


def _callback(q):
    try:
        _call("answerCallbackQuery", callback_query_id=q["id"])
    except Exception:
        pass
    chat = str(q["from"]["id"])
    origin = q.get("message", {}).get("chat", {})
    if not chat or not workspace(chat) or origin.get("type") != "private" or str(origin.get("id")) != chat:
        return
    action, _, value = q.get("data", "").partition(":")
    if action == "crm":
        return crm.click(chat, value, q.get("message", {}).get("message_id"))
    if action == "ui" and _waiting.get(chat) == "crm":
        crm.clear(chat)
    if action in ("post", "cancel"):
        pending = _pending.get(chat)
        if not pending or pending[0] != value:
            return send("Эта кнопка больше не активна.", chat)
        _, created, targets, file_id, name, caption = _pending.pop(chat)
        if action == "cancel":
            return send("Отправка отменена.", chat)
        accounts = _accounts()
        if (time.monotonic() - created > 600 or targets != tuple(a["id"] for a in accounts)
                or dry_run()):
            return send("Подтверждение устарело. Видео не отправлено.", chat)
        send(f"Публикую «{name}». Пришлю результат по каждому профилю.", chat)
        threading.Thread(target=_publish_video, args=(file_id, name, caption, chat, accounts),
                         daemon=True).start()
    elif action == "ready":
        _waiting.pop(chat, None)
        _finish_add(value, chat)
    elif action == "ui" and value in ("ab_on", "ab_off"):
        if (value == "ab_on") != _ab_enabled():
            _command(chat, "/ab")
        else:
            _settings(chat)
    elif action == "ui" and value in (
            "home", "limit", "add", "videos", "dashboard", "help", "pinterest", "trends",
            "stats", "posts", "schedule", "settings", "pause", "resume", "cancel", "app"):
        _command(chat, "/" + value, q.get("message", {}).get("message_id"))


def _register_app(chat=None):
    # Telegram's private-chat menu is separate from the Main Mini App in BotFather.
    chat = chat or owner()
    if not workspace(chat) or not token() or not dashboard_url().startswith("https://"):
        return
    state = "tg_app_menu" if chat == owner() else "tg_secondary_menu"
    try:
        button = {"type":"web_app", "text":"Миниапп", "web_app":{"url":dashboard_url()}}
        if _call("getChatMenuButton", chat_id=chat) != button:
            _call("setChatMenuButton", chat_id=chat, menu_button=button)
        actual = _call("getChatMenuButton", chat_id=chat)
        ok = (actual.get("type") == "web_app" and actual.get("web_app",{}).get("url")==dashboard_url())
        db.set_state(state, "ready" if ok else "mismatch")
    except Exception as exc:
        db.set_state(state, type(exc).__name__)


def _register_commands(chat=None):
    """Install commands for an authorized private chat."""
    chat = chat or owner()
    if not workspace(chat) or not token():
        return
    commands = {"menu":"Главное меню", "pinterest":"Pinterest", "partners":"Партнёры",
                "trends":"Тренды", "app":"Миниапп", **crm.COMMANDS, "stats":"Статистика Pinterest",
                "posts":"Последние пины", "schedule":"Расписание",
                "dashboard":"Дашборд Pinterest", "videos":"Видеоканалы", "settings":"Настройки",
                "help":"Команды и примеры", "cancel":"Отменить ввод"}
    state = "tg_crm_commands" if chat == owner() else "tg_secondary_commands"
    scope = {"type":"chat","chat_id":chat}
    try:
        existing = _call("getMyCommands",scope=scope)
        for item in existing:
            commands.setdefault(item["command"],item["description"])
        if len(commands)>100:
            raise ValueError("Too many existing commands")
        menu = [{"command":name,"description":label} for name,label in commands.items()]
        if existing!=menu:
            _call("setMyCommands",scope=scope,commands=menu)
        db.set_state(state,"ready")
    except Exception as exc:
        db.set_state(state,type(exc).__name__)


def _command(chat, text, message_id=None):
    if text in (crm.REPORT, "/summary"):
        return crm.summary(chat)
    crm.clear(chat)
    _waiting.pop(chat, None)
    _pending.pop(chat, None)
    if text.startswith("/"):
        parts = text[1:].split(maxsplit=1)
        if parts:
            cmd, _, target = parts[0].lower().partition("@")
            if target and target != (db.get_state("tg_me") or "").lower():
                return
            if cmd in crm.COMMANDS:
                return crm.command(chat,cmd,parts[1] if len(parts)>1 else "")
    if text in (B_HOME, B_MAIN, "/home", "/start", "/menu", B_CANCEL, "/cancel", "Главное меню"):
        _home(chat, message_id)
    elif text in (B_PIN, "Pinterest", "/pinterest"):
        _screen(chat, message_id, _overview(), _pin_rows())
    elif text in (B_APP, "Миниапп", "/app"):
        if not dashboard_url().startswith("https://"):
            return send("Адрес миниаппа пока не настроен.", chat)
        send("Джарвис · Миниапп", chat, reply_markup={"inline_keyboard": [
             [mini_button("Открыть приложение")], [main_button()]]})
    elif text in (B_PARTNERS, "Партнёры", "Партнеры", "/partners", crm.MENU, "/crm"):
        crm.home(chat)
    elif text in (B_STATS, "/stats"):
        _screen(chat, message_id, stats_text(), [[_dashboard_button()], [{"text": B_PIN, "callback_data":"ui:pinterest"}, main_button()]])
    elif text in (B_POSTS, "/posts"):
        with db.conn() as c:
            pins = c.execute("SELECT title, account_id, created_at, pin_id FROM posts "
                             "WHERE status='posted' ORDER BY created_at DESC LIMIT 5").fetchall()
        tz = _zone()
        lines = ["📌 Последние пины"]
        buttons = []
        for i, pin in enumerate(pins, 1):
            stamp = dt.datetime.fromtimestamp(pin["created_at"], tz).strftime("%d.%m %H:%M")
            title = " ".join((pin["title"] or "Без названия").split())[:100]
            lines.extend(["", f"{i}. {title}", f"{pin['account_id']}  ·  {stamp}"])
            if str(pin["pin_id"]).isdigit():
                buttons.append({"text":str(i), "url":f"https://www.pinterest.com/pin/{pin['pin_id']}/"})
        if not pins:
            lines.append("Здесь появятся опубликованные пины.")
        markup = {"inline_keyboard": ([buttons] if buttons else []) + [[{"text": B_PIN, "callback_data":"ui:pinterest"}, main_button()]]}
        _screen(chat, message_id, "\n".join(lines), markup["inline_keyboard"])
    elif text in (B_PLAN, "/schedule"):
        _screen(chat, message_id, _schedule(), _pin_rows())
    elif text in (B_SETTINGS, "/settings"):
        _settings(chat, message_id)
    elif text in (B_HELP, "/help"):
        send("💬 Как пользоваться ботом\n\n"
             "/crm — контакты     /summary — сводка\n"
             "/new — заполнить по шагам или сразу сохранить со статусом «Написал»\n"
             "/new @username instagram.com/profile\n"
             "/find — поиск     /tasks — задачи\n"
             "/remind @username — выбрать действие и время\n\n"
             "Сменить статус по нику Telegram\n"
             "/wrote @username — написал, напомнить завтра\n"
             "/talk @username — переговоры\n"
             "/deal @username — сотрудничество, проверить через день\n"
             "/reject @username — отказ\n\n"
             "/menu — главное меню    /app — миниапп\n"
             "/pinterest — обзор    /trends — тренды и каналы\n"
             "Статистика — результаты пинов за неделю.\n"
             "Расписание — дневные и ночные окна.\n"
             "Настройки — аккаунты, лимиты, тесты и дашборд.\n\n"
             "Пришлите видео до 20 МБ и подтвердите отправку.\n"
             "/cancel — отменить ввод и вернуться в обзор.", chat)
    elif text in (B_PAUSE, "/pause", B_RESUME, "/resume"):
        pause = text in (B_PAUSE, "/pause")
        db.set_state("paused", "1" if pause else "0")
        _screen(chat, message_id, _mode() + "\nИзменение касается расписания всех аккаунтов.", _pin_rows())
    elif text in (B_TRENDS, "Тренды", "/trends"):
        _trend_menu(chat, message_id)
    elif text in (B_DASH, "/dashboard"):
        if not env("PUBLIC_BASE_URL").startswith("https://"):
            return send("Защищённая ссылка пока недоступна.", chat)
        send("Аналитика Pinterest · выберите аккаунт и период в приложении.", chat,
             reply_markup={"inline_keyboard": [[_dashboard_button()], [main_button()]]})
    elif text in (B_AB, "/ab"):
        _toggle_ab(chat)
    elif text in (B_LIMIT, "/limit"):
        from .pipeline import daily_limit
        accs = _accounts()
        if not accs:
            return send("Сначала подключите аккаунт.", chat)
        _waiting[chat] = "limit"
        rows = [f"{a['id']}  ·  {daily_limit(a)}" for a in accs]
        example = "20" if len(accs) == 1 else accs[0]["id"] + " 20"
        send("Дневные лимиты\n" + "\n".join(rows) + "\n\nВведите " +
             ("число" if len(accs) == 1 else "аккаунт и число") +
             f" от 0 до 200.\nНапример, {example}.\nНочное расписание задаётся отдельно.", chat)
    elif text in (B_ADD, "/add"):
        _waiting[chat] = "add"
        send("Новый профиль\n\nПридумайте имя из 3–30 латинских букв, цифр или знаков _. Например, studio_2.", chat)
    elif text in (B_VIDEO, "/videos"):
        _video_menu(chat)
    else:
        send("Выберите раздел в меню или нажмите /help.", chat)


def handle(update: dict) -> None:
    if "my_chat_member" in update:
        return _group_added(update["my_chat_member"])
    if "callback_query" in update:
        return _callback(update["callback_query"])
    msg = update.get("message") or {}
    chat = str(msg.get("chat", {}).get("id", ""))
    if not chat or msg.get("chat", {}).get("type") != "private" or str(msg.get("from", {}).get("id", chat)) != chat:
        return
    text = (msg.get("text") or "").strip()
    current = owner()
    if not current:
        code = env("TG_CLAIM_CODE").strip()
        claim = text.removeprefix("/start ").strip()
        if not code or not hmac.compare_digest(claim.encode(), code.encode()):
            return send("Для первого входа нужен код владельца TG_CLAIM_CODE. "
                        "Отправьте только код в этом чате.", chat, reply_markup={"remove_keyboard": True})
        db.set_state("tg_owner", json.dumps({"id": chat, "code": code}))
        _register_commands()
        _register_app()
        text = "/start"
    elif not workspace(chat):
        return
    elif chat != current and (text in ("/menu", "/start") or db.get_state("tg_secondary_menu") != "ready"):
        _register_commands(chat)
        _register_app(chat)
    db.set_state("tg_last_message", time.strftime("%H:%M:%S UTC: owner", time.gmtime()))
    vid = msg.get("video") or (msg.get("document") if str((msg.get("document") or {}).get("mime_type", ""))
                               .startswith("video/") else None)
    if vid:
        crm.clear(chat)
        _waiting.pop(chat, None)
        _pending.pop(chat, None)
        return _video_prompt(vid, msg, chat)
    if text.startswith("/start "):
        text = "/start"
    if text.startswith("/") or text in (B_PIN, B_PARTNERS, B_TRENDS, B_APP, B_MAIN, B_HOME, B_CANCEL, B_STATS, B_POSTS, B_PLAN, B_HELP, B_SETTINGS,
                                         B_DASH, B_PAUSE, B_RESUME, B_LIMIT, B_ADD, B_AB, B_VIDEO, crm.MENU, crm.REPORT):
        return _command(chat, text)
    if chat in _waiting:
        if not text:
            return send("Пришлите текст или нажмите «Отмена».", chat)
        if _waiting[chat] == "crm":
            return crm.answer(chat, text)
        return {"limit": _set_limit, "add": _add_account, "videos": _video_edit}[_waiting[chat]](text, chat)
    if crm.quick(chat, text):
        return
    if text in ("Партнёры","Партнеры","Pinterest","Тренды","Миниапп","Главное меню"):
        return _command(chat, text)
    _home(chat)


def _loop() -> None:
    offset = 0
    try:
        me = _call("getMe")
        db.set_state("tg_profile_app", "configured" if me.get("has_main_web_app") else "missing")
        hook = _call("getWebhookInfo").get("url", "")
        db.set_state("tg_me", me.get("username", ""))
        _bind_workspace(me)
        if hook:  # another service receives this bot's messages; getUpdates would fail
            db.set_state("tg_error", f"webhook set: {hook.split('/')[2] if '//' in hook else hook}"[:200])
    except Exception as e:
        db.set_state("tg_error", f"start: {type(e).__name__}")
    _register_commands()
    _register_app()
    if workspace(SECONDARY_ID) and db.get_state("tg_secondary_menu") == "ready":
        _register_commands(SECONDARY_ID)
        _register_app(SECONDARY_ID)
    while True:
        try:
            updates = _call("getUpdates", offset=offset, timeout=50, allowed_updates=["message", "callback_query", "my_chat_member"])
            db.set_state("tg_error", "")
            for u in updates:
                offset = u["update_id"] + 1
                try:
                    handle(u)
                except Exception as exc:
                    log.warning("telegram update failed: %s", type(exc).__name__)
                    db.set_state("tg_handler_error", type(exc).__name__)
                    chat = str(u.get("message", {}).get("chat", {}).get("id"))
                    if workspace(chat):
                        send("Не получилось завершить действие. Откройте /menu и проверьте состояние.", chat)
                else:
                    if db.get_state("tg_handler_error"):
                        db.set_state("tg_handler_error", "")
        except Exception as e:
            log.warning("telegram polling: %s", type(e).__name__)
            db.set_state("tg_error", type(e).__name__)
            time.sleep(10)


def start() -> None:
    if token():
        # HTTPX INFO messages can include Telegram credentials in request URLs.
        logging.getLogger("httpx").setLevel(logging.WARNING)
        threading.Thread(target=_loop, daemon=True, name="telegram").start()
        log.info("telegram bot started")
