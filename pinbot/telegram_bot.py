"""Telegram bot for Denis: stats, pause/resume, pins per day, A/B test, adding Pinterest accounts, error alerts.

The primary login uses the claim code. One additional Telegram ID can manage the same workspace.
"""
import datetime as dt
import hmac
from html import escape
import secrets
from zoneinfo import ZoneInfo
import json
import logging
import re
import threading
import time

import httpx

from . import db, crm, support, voice, soul_video, video_upload, memory, radar
from . import shorts, shorts_queue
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


def _main_rows(chat=None):
    return [[{"text": B_PIN, "callback_data":"ui:pinterest"},
             {"text": B_PARTNERS, "callback_data":"crm:home"}],
            [{"text": B_TRENDS, "callback_data":"ui:trends"}, mini_button(B_APP)],
            [{"text":"☀️ Мой день", "callback_data":"day:show"},memory.button("🧠 Второй мозг","home")],
            [{"text":"🔎 Конкуренты","callback_data":"radar:home"},{"text":"💬 Поддержка", "callback_data":"helpdesk:menu"}],
            [shorts.button("▶️ YouTube Shorts","home"),main_button()] if not chat or chat==owner() else [main_button()]]


def _keyboard(chat):
    if chat in _waiting:
        return _inline([(B_CANCEL, "ui:cancel"), (B_MAIN, "ui:home")])
    return {"inline_keyboard": [[main_button()]]}


def _screen(chat, message_id, text, rows, **extra):
    if message_id and len(text) < 3900:
        try:
            return _call("editMessageText", chat_id=chat, message_id=message_id, text=text,
                         disable_web_page_preview=True, reply_markup={"inline_keyboard": rows}, **extra)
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
    _screen(chat, message_id,
            f"<b>Джарвис</b>   •   <i>{midnight:%d.%m}</i>\n\n"
            f"📌  <b>Pinterest</b>\nПинов сегодня  •  {pins}\n\n"
            f"👥  <b>Партнёры</b>\nКонтактов  •  {people}     Задач на сегодня  •  {due}\n\n"
            f"🔥  <b>Тренды</b>\nВидео в подборке  •  {clips}\n\n"
            "<i>Все команды — /help</i>", _main_rows(chat), parse_mode="HTML")


def _pin_back():
    return [{"text": B_PIN, "callback_data":"ui:pinterest"}, main_button()]


def _pin_rows():
    paused = db.get_state("paused") == "1"
    switch = (B_RESUME,"ui:resume") if paused else (B_PAUSE,"ui:pause")
    keys = _inline([(B_STATS,"ui:stats"), (B_POSTS,"ui:posts")],
                   [(B_PLAN,"ui:schedule"), switch],
                   [("🎬 Загрузить видео","ui:upload"), ("📊 Видео","vstats:30:all")],
                   [(B_SETTINGS,"ui:settings"), (B_HELP,"ui:help")])["inline_keyboard"]
    return keys + [[_dashboard_button()], [main_button()]]


def _video_report(chat,mid=None,days=30,account="all"):
    from . import video_stats
    scopes=[("Все","all")]+[(a["id"],a["id"]) for a in _accounts() if len(a["id"].encode())<=50]
    filters=[(("✓ " if k==account else "")+title,f"vstats:{days}:{k}") for title,k in scopes]
    rows=_inline([(("✓ " if n==days else "")+f"{n} дней",f"vstats:{n}:{account}") for n in (7,30)],
                 *[filters[i:i+3] for i in range(0,len(filters),3)])["inline_keyboard"]
    rows+=[[mini_button("Открыть все видео","analytics&kind=video")],_pin_back()]
    _screen(chat,mid,video_stats.text(days,None if account=="all" else account),rows,parse_mode="HTML")


def _trend_menu(chat, message_id=None):
    keys = [[mini_button("🔥 Видеотренды", "trends")],
            [mini_button("Новые", "fresh"), mini_button("Избранное", "saved")],
            [mini_button("Каналы и уведомления", "settings")],
            [{"text": "Каналы в боте", "callback_data": "ui:videos"}], [main_button()]]
    from . import trends
    info = trends.summary()
    text = ["<b>🔥 Тренды</b>", "",
            f'Уникальных видео  •  <b>{info["unique_clips"]}</b>',
            f'Каналов с видео  •  <b>{info["sources"]}</b>',"",
            "<i>В топе — ролики, которые набирают больше просмотров, чем обычно на канале.</i>"]
    _screen(chat, message_id, "\n".join(text), keys, parse_mode="HTML")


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
            if cut > 1600 or (extra.get("parse_mode") == "HTML" and cut > 0):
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
    lines = [f"<b>📌 Pinterest</b>  •  <i>{now:%d.%m}</i>", _mode()]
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
            lines += ["", f"<b>{escape(name)}</b>", f"Сегодня  •  <b>{done} из {cap}</b>"]
            if errs:
                lines.append(f"Ошибок  •  {errs}")
            if last:
                lines.append("<i>Последний пин  " + dt.datetime.fromtimestamp(last, tz).strftime("%d.%m в %H:%M") + "</i>")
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
    lines += ["", f"<i>Часовой пояс  •  {escape(tz.key)}</i>"]
    return "\n".join(lines)


def _schedule():
    from .pipeline import daily_limit, night_count
    lines = [f"<b>Расписание</b>  •  <i>{escape(_zone().key)}</i>", _mode()]
    for a in _accounts():
        lines.extend(["", "<b>"+escape(a["id"])+"</b>"])
        window = a.get("window")
        if not window:
            lines.append("Время не задано")
            continue
        lines.append(escape(" – ".join(window)) + f"  •  до {daily_limit(a)} днём")
        if night_count(a):
            hours = a["night"].get("window", ["00:00","08:00"])
            lines.append(escape(" – ".join(hours)) + f"  •  до {night_count(a)} ночью")
    return "\n".join(lines)


def stats_text() -> str:
    from . import stats
    lines = [_overview(details=True)]
    week = stats.summarize(stats.rows(7))
    if week["pins"]:
        f = stats.fmt
        lines += ["", "<b>За последние 7 дней</b>",
                  f"Показы  •  <b>{f(week['impressions'])}</b>",
                  f"Сохранения  •  <b>{f(week['saves'])}</b>",
                  f"Клики по пинам  •  <b>{f(week['clicks'])}</b>",
                  f"Переходы  •  <b>{f(week['outbound'])}</b>  ·  CTR {f(week['ctr'], '%')}",
                  f"<i>Показы известны для {week['measured']} из {week['pins']} пинов.</i>",
                  "<i>Суммы накопительные. Прочерк означает, что данных нет.</i>"]
    if db.get_state("stats_error"):
        lines.append("⚠️ Часть статистики не обновилась.")
    ab = stats.by("variant", 7)
    if len(ab) > 1:
        from .overlay import HOOKS
        names = {"prompt": "Промпт на фото", "hook": "«Нейрофото»", **{k: f"«{v[1]}»" for k, v in HOOKS.items()}}
        lines += ["", "<b>A/B-тест</b>"] + [f"  {escape(str(names.get(v['name'], v['name'])))}  •  {v['pins']} пинов, "
                                       f"показы {stats.fmt(v['impressions'])}, клики {stats.fmt(v['clicks'])}, CTR {stats.fmt(v['ctr'], '%')}" for v in ab]
    fm = stats.by("format", 7)
    if len(fm) > 1:
        lines += ["", "<b>Форматы</b>"] + [f"  {escape(str(v['name']))}  •  {v['pins']} пинов, показы {stats.fmt(v['impressions'])}, клики {stats.fmt(v['clicks'])}, CTR {stats.fmt(v['ctr'], '%')}"
                                    for v in fm]
    upd = db.get_state("stats_updated")
    if upd:
        try:
            when = dt.datetime.fromtimestamp(float(upd), _zone()).strftime("%d.%m в %H:%M")
        except (ValueError, OverflowError, OSError):
            when = "время неизвестно"
        lines += ["", "<i>Обновлено  •  " + when + "</i>"]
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
    lines = [f"<b>Источники видео • {len(chs)}</b>", ""]
    lines += ["@"+escape(ch) for ch in chs] or ["<i>Каналы пока не добавлены.</i>"]
    lines += ["", f"Получатель  •  <b>{escape(group)}</b>" if group else
              "<i>Добавь бота в группу для получения видео.</i>", "",
              "Добавить  •  <code>+channel</code>", "Убрать  •  <code>-channel</code>",
              "Один @ник всегда открывает партнёров.",
              "<i>Каждый канал с новой строки. При добавлении бот отправит в группу до двух последних видео.</i>"]
    send("\n".join(lines),chat,parse_mode="HTML")


def _video_edit(text: str, chat: str) -> None:
    from . import videos
    chs = {c.lower(): c for c in videos.channels()}
    added, removed, bad = [], [], []
    for part in re.split(r"[\s,]+", text.strip()):
        if not part:
            continue
        name = videos.channel_name(part.removeprefix("+").removeprefix("-"))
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


def _publish_video(file_id: str, name: str, caption: str, chat: str, accounts: list[dict], *, fixed=False) -> None:
    """Download a video Denis sent and publish it as a video pin on the selected accounts (one video at a time)."""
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
                pin = video_pins.publish(acc, path, caption, fixed=fixed, label=name)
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
    return {"menu_version": 5, "mini_menu": db.get_state("tg_app_menu"), "shorts":shorts_queue.status(chat),
            "radar":radar.status(chat), "morning":"10:00 Europe/Moscow", "notebook":True,
            "profile_app": db.get_state("tg_profile_app"), "mini_crm": True,
            "secondary_enabled": bool(workspace(SECONDARY_ID)), "business": support.diagnostics(), "voice": voice.diagnostics(), "soul": soul_video.diagnostics(), "video_upload": True,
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
    _screen(chat, message_id, "<b>Pinterest • Настройки</b>\n\n"
            "<b>Лимиты</b>  •  отдельно для каждого профиля\n"
            "<b>A/B-тест</b>  •  для всех профилей\n\n"
            "<i>Каналы и уведомления находятся в разделе «Тренды».</i>",
            markup["inline_keyboard"], parse_mode="HTML")


def _video_prompt(vid, msg, chat, notice=""):
    caption = msg.get("caption") or ""
    nonce = secrets.token_hex(8)
    row = soul_video.offer(chat, vid, caption, nonce)
    if vid.get("file_size", 0) > 20 * 1024 * 1024:
        return send(notice+"Видео больше 20 МБ. Пришлите файл меньшего размера.", chat)
    targets = () if dry_run() else tuple(a["id"] for a in _accounts())
    if not targets:
        if row:
            return send(notice+"Видео получено. Для разбора выбери «Промпт SOUL».", chat, reply_markup=_inline(row))
        return send(notice+"Для разбора SOUL пришли видео до 60 секунд и 20 МБ.", chat)
    name = vid.get("file_name") or f"Видео · {vid.get('duration', 0)} с"
    _pending[chat] = (nonce, time.monotonic(), targets, vid["file_id"], name, caption)
    send(notice+f"🎬 {name}\n{caption[:400]}\n\nЧто сделать с видео?\n"
         f"Pinterest · {', '.join(targets)}\nРучная отправка не зависит от паузы расписания.\n"
         "Подтверждение действует 10 минут.", chat,
         reply_markup=_inline([("Опубликовать в Pinterest", "post:"+nonce), (B_CANCEL, "cancel:"+nonce)],
                              *([row] if row else [])))


def _callback(q):
    try:
        _call("answerCallbackQuery", callback_query_id=q["id"])
    except Exception:
        pass
    chat = str(q["from"]["id"])
    origin = q.get("message", {}).get("chat", {})
    if not chat or origin.get("type") != "private" or str(origin.get("id")) != chat:
        return
    action, _, value = q.get("data", "").partition(":")
    if action=="yt":
        if chat!=owner():return
        crm.clear(chat)
        _waiting.pop(chat,None)
        _pending.pop(chat,None)
        video_upload.clear(chat)
        soul_video.clear(chat)
        voice.cancel(chat)
        return shorts.click(chat,value,q.get("message",{}).get("message_id"))
    shorts.clear(chat)
    if _waiting.get(chat) in ("yt_slots","yt_description"):_waiting.pop(chat,None)
    if action == "helpdesk" and support.scope(chat):
        return support.click(chat, value, q.get("message", {}).get("message_id"))
    if not workspace(chat):
        return
    if _waiting.get(chat) in ("mem_save","mem_search"):
        _waiting.pop(chat,None)
    if action in ("mem","radar","day"):
        mid=q.get("message",{}).get("message_id")
        crm.clear(chat)
        _waiting.pop(chat,None)
        video_upload.clear(chat)
        if action=="mem":
            return memory.click(chat,value,mid)
        if action=="radar":
            return radar.show(chat,value,mid)
        return crm.summary(chat,mid=mid,full=True)
    if action == "vstats":
        days, _, account = value.partition(":")
        if days in ("7","30") and (account=="all" or account in [a["id"] for a in _accounts()]):
            return _video_report(chat,q["message"].get("message_id"),int(days),account)
        return
    if action == "upload":
        return video_upload.click(chat,value,q["message"].get("message_id"))
    if action == "soul":
        return soul_video.click(chat, value, q["message"].get("message_id"))
    if action == "voice":
        return voice.click(chat, value, q.get("message", {}).get("message_id"))
    if action == "crm":
        return crm.click(chat, value, q.get("message", {}).get("message_id"))
    if action == "ui" and _waiting.get(chat) == "crm":
        crm.clear(chat)
    if action in ("post", "cancel"):
        pending = _pending.get(chat)
        if not pending or pending[0] != value:
            return send("Эта кнопка больше не активна.", chat)
        soul_video.clear(chat)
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
            "home", "limit", "add", "videos", "upload", "dashboard", "help", "pinterest", "trends",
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
    commands = {"menu":"Главное меню","morning":"Мой день · общая сводка",
                "brain":"Второй мозг · все записи","save":"Сохранить текст или ответ на сообщение",
                "recall":"Найти запись по словам","watch":"Конкуренты · изменения и источники",
                "pinterest":"Pinterest", "partners":"Партнёры",
                "trends":"Тренды", "app":"Миниапп", "support":"Поддержка клиентов", **crm.COMMANDS, "stats":"Статистика Pinterest",
                "posts":"Последние пины", "schedule":"Расписание",
                "dashboard":"Дашборд Pinterest", "videos":"Видеоканалы", "settings":"Настройки",
                "videostats":"Статистика видеопинов",
                "soul":"Промпт по ролику", "upload":"Загрузить видео в Pinterest",
                "voice":"Голосовые команды", "reminders":"Личные напоминания",
                "help":"Команды и примеры", "cancel":"Отменить ввод"}
    if chat == owner():
        commands["youtube"]="YouTube Shorts · очередь и расписание"
        commands["codex"]="Подключить Codex для рилсов"
        commands["gemini"]="Подключить Gemini для рилсов"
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


def _command(chat, text, message_id=None, *, keep_input=False):
    if not keep_input:
        shorts.clear(chat)
        if _waiting.get(chat) in ("yt_slots","yt_description"):_waiting.pop(chat,None)
    if text in (crm.REPORT, "/summary"):
        return crm.summary(chat)
    if not keep_input:
        crm.clear(chat)
        _waiting.pop(chat, None)
        _pending.pop(chat, None)
        video_upload.clear(chat)
        voice.cancel(chat)
        soul_video.clear(chat)
    if text.startswith("/"):
        parts = text[1:].split(maxsplit=1)
        if parts:
            cmd, _, target = parts[0].lower().partition("@")
            if target and target != (db.get_state("tg_me") or "").lower():
                return
            arg=parts[1].strip() if len(parts)>1 else ""
            if cmd=="morning":
                return crm.summary(chat,full=True,mid=message_id)
            if cmd=="watch":
                return radar.show(chat,"add:"+arg if arg else "home",message_id)
            if cmd in ("youtube","shorts") and chat==owner():
                return shorts.home(chat,message_id)
            if cmd=="soul10" and chat==owner() and not keep_input:
                return shorts.start_batch(chat,message_id,arg)
            if cmd=="brain":
                return memory.home(chat,message_id)
            if cmd=="save":
                return memory.capture(chat,{"text":arg}) if arg else memory.click(chat,"save",message_id)
            if cmd=="recall":
                return memory.listing(chat,query=arg[:200]) if arg else memory.click(chat,"search",message_id)
            if cmd == "videostats":
                return _video_report(chat,message_id)
            if cmd == "upload":
                return video_upload.start(chat,message_id)
            if cmd in ("soul","gemini","codex"):
                from . import gemini
                primary=owner()
                if cmd!="soul" and primary!=chat:
                    return send("Настройки доступны с основного аккаунта.",chat)
                rows=[[main_button()]]
                if primary==chat and dashboard_url().startswith("https://"):
                    if cmd!="codex":
                        rows.insert(0,[{"text":"Настроить Gemini","web_app":{"url":dashboard_url()+"/gemini"}}])
                    if cmd!="gemini":
                        rows.insert(0,[{"text":"Настроить Codex","web_app":{"url":dashboard_url()+"/codex"}}])
                if cmd=="codex":
                    return _screen(chat,message_id,"<b>Codex · Промпт SOUL</b>\n\n"
                        "Открой настройку и подтверди вход на сайте OpenAI. Сессия сохранится на сервере Джарвиса. "
                        "Код никому не отправляй, в том числе боту.",rows,parse_mode="HTML")
                status="Gemini 3.8 Flash подключена" if gemini.configured(primary) else "Gemini не подключена"
                if cmd=="soul" and not gemini.configured(primary):
                    status="Промпты по видео · Codex"
                info=(soul_video.HELP if cmd=="soul" else
                      "Для бесплатного доступа выбери проект Google AI Studio без оплаты. "
                      "Ключ вводи только в форме. Не присылай его в чат.")
                return _screen(chat,message_id,"<b>"+status+"</b>\n\n"+info,rows,parse_mode="HTML")
            if cmd == "voice":
                return voice.help_screen(chat)
            if cmd == "reminders":
                return voice.reminders(chat)
            if cmd == "support":
                return support.menu(chat, message_id)
            if cmd in crm.COMMANDS:
                return crm.command(chat,cmd,parts[1] if len(parts)>1 else "")
    if text in (B_HOME, B_MAIN, "/home", "/start", "/menu", B_CANCEL, "/cancel", "Главное меню"):
        _home(chat, message_id)
    elif text in (B_PIN, "Pinterest", "/pinterest"):
        _screen(chat, message_id, _overview(), _pin_rows(),parse_mode="HTML")
    elif text in (B_APP, "Миниапп", "/app"):
        if not dashboard_url().startswith("https://"):
            return send("Адрес миниаппа пока не настроен.", chat)
        send("Джарвис · Миниапп", chat, reply_markup={"inline_keyboard": [
             [mini_button("Открыть приложение")], [main_button()]]})
    elif text in (B_PARTNERS, "Партнёры", "Партнеры", "/partners", crm.MENU, "/crm"):
        crm.home(chat)
    elif text in (B_STATS, "/stats"):
        _screen(chat, message_id, stats_text(), [[_dashboard_button()], [{"text":"Статистика видео","callback_data":"vstats:30:all"}], _pin_back()],parse_mode="HTML")
    elif text in (B_POSTS, "/posts"):
        with db.conn() as c:
            pins = c.execute("SELECT title, account_id, created_at, pin_id FROM posts "
                             "WHERE status='posted' ORDER BY created_at DESC LIMIT 5").fetchall()
        tz = _zone()
        lines = ["<b>Последние пины</b>"]
        for pin in pins:
            stamp = dt.datetime.fromtimestamp(pin["created_at"], tz).strftime("%d.%m в %H:%M")
            title = escape(" ".join((pin["title"] or "Без названия").split())[:100])
            if str(pin["pin_id"]).isdigit():
                title = f'<a href="https://www.pinterest.com/pin/{pin["pin_id"]}/">{title}</a>'
            lines.extend(["", title, f'<i>{escape(pin["account_id"])} • {stamp}</i>'])
        if not pins:
            lines.append("\n<i>Здесь появятся опубликованные пины.</i>")
        _screen(chat, message_id, "\n".join(lines), [_pin_back()],parse_mode="HTML")
    elif text in (B_PLAN, "/schedule"):
        _screen(chat, message_id, _schedule(), _pin_rows(),parse_mode="HTML")
    elif text in (B_SETTINGS, "/settings"):
        _settings(chat, message_id)
    elif text in (B_HELP, "/help"):
        _screen(chat, message_id,
                "<b>Быстрые команды</b>\n/menu  Главное меню     /app  Миниапп\n\n"
                "<b>Мой день · 10:00 мск</b>\n/morning  Общая сводка\n"
                "/brain  Второй мозг     /save  Записать\n/recall  Поиск по словам\n"
                "/watch  Конкуренты     /watch @channel  Добавить канал\n\n"
                "/youtube  YouTube Shorts · для владельца\n\n"
                "<b>Голос</b>\n/voice  Примеры     /reminders  Личные напоминания\n\n"
                "<b>Поддержка</b>\n/support  Обращения и ответы\n\n"
                "<b>Партнёры</b>\n/partners  Контакты     /find  Найти\n"
                "/summary  Сводка     /tasks  Задачи\n/remind  Назначить напоминание\n\n"
                "<b>Добавить контакт</b>\nПришли @ник или t.me/username из любого раздела.\n"
                "<i>Если контакт уже есть, открою карточку.</i>\n/new  Заполнить по шагам\n"
                "<code>/new @username instagram.com/profile</code>\n"
                "<i>В одну строку — сразу со статусом «Написал».</i>\n\n"
                "<b>Сменить статус</b>  •  <i>добавь @ник</i>\n"
                "/wrote  Написал\n/talk  Переговоры\n/deal  Сотрудничество\n/reject  Отказ\n\n"
                "<b>Pinterest</b>\n/pinterest  Обзор     /stats  Статистика\n"
                "/schedule  Расписание     /settings  Настройки\n"
                "<i>Для публикации пришли видео до 20 МБ и подтверди отправку.</i>\n\n"
                "<b>Тренды</b>\n/trends  Подборки     /videos  Каналы\n\n"
                "/cancel  Отменить ввод", [[main_button()]], parse_mode="HTML")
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
        rows = [f"{escape(a['id'])}  •  <b>{daily_limit(a)}</b>" for a in accs]
        example = "20" if len(accs) == 1 else accs[0]["id"] + " 20"
        send("<b>Пины в день</b>\n\n" + "\n".join(rows) +
             "\n\nПришли лимит от 0 до 200\n" + f"<code>{escape(example)}</code>\n"
             "<i>Ночное расписание задаётся отдельно.</i>", chat, parse_mode="HTML")
    elif text in (B_ADD, "/add"):
        _waiting[chat] = "add"
        send("<b>Новый профиль Pinterest</b>\n\nПридумай имя длиной от 3 до 30 символов.\n"
             "<i>Латинские буквы, цифры и знак _</i>\n\nПример  •  <code>studio_2</code>", chat, parse_mode="HTML")
    elif text in (B_VIDEO, "/videos"):
        _video_menu(chat)
    else:
        send("Выберите раздел в меню или нажмите /help.", chat)


def handle(update: dict) -> None:
    if any(key in update for key in support.UPDATES):
        try:
            support.handle(update)
        except Exception as exc:
            db.set_state("support_error", type(exc).__name__)
            raise
        if db.get_state("support_error"):
            db.set_state("support_error", "")
        return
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
    # Forwarded material is data, never a command or a customer reply.
    if workspace(chat) and not msg.get("business_connection_id") and not msg.get("sender_business_bot"):
        if memory.forwarded(msg) and not (msg.get("video") or
                str((msg.get("document") or {}).get("mime_type","")).startswith("video/")):
            if _waiting.get(chat) in ("mem_save","mem_search"):
                _waiting.pop(chat,None)
            return memory.capture(chat,msg)
        if text=="/save" and msg.get("reply_to_message"):
            return memory.capture(chat,msg["reply_to_message"])
        if msg.get("voice") and _waiting.get(chat)=="mem_save":
            _waiting.pop(chat,None)
            return memory.capture(chat,msg)
    if current and text.startswith("/start support_"):
        return support.pair(chat, text)
    if msg.get("voice") and workspace(chat):
        return voice.receive(chat, msg)
    if current and support.scope(chat):
        if support.photo_command(chat, msg):
            return
        if support.edit_reply(chat, msg):
            return
        if text.startswith("/start bizChat") or not workspace(chat):
            return support.menu(chat)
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
    if chat==current and not msg.get("business_connection_id") and not msg.get("sender_business_bot"):
        if text.startswith("/start yt10_"):
            return _command(chat,"/soul10 "+text.removeprefix("/start yt10_"))
        if text=="+" and msg.get("reply_to_message") and chat in shorts._drafts:
            original=msg["reply_to_message"]
            if (str(original.get("from",{}).get("id"))==chat
                    and str(original.get("chat",{}).get("id"))==chat
                    and not original.get("business_connection_id") and not original.get("sender_business_bot")):
                previous=original.get("video") or original.get("document")
                if previous and shorts.receive(chat,previous,original):
                    return
    vid = msg.get("video") or (msg.get("document") if str((msg.get("document") or {}).get("mime_type", ""))
                               .startswith("video/") else None)
    if vid:
        if shorts.receive(chat,vid,msg):
            return
        if video_upload.receive(chat,vid,msg):
            return
        notice=""
        if memory.forwarded(msg) or _waiting.get(chat)=="mem_save":
            ident,added=memory.save(chat,msg)
            if ident:
                notice=("✓ Сохранено во «Второй мозг»" if added else "Уже во «Втором мозге»")+" · /brain\n\n"
        crm.clear(chat)
        _waiting.pop(chat, None)
        _pending.pop(chat, None)
        return _video_prompt(vid, msg, chat,notice)
    if _waiting.get(chat)=="yt_description" and text and not text.startswith("/") and not msg.get("business_connection_id") and not msg.get("sender_business_bot"):
        return shorts.save_description(chat,text)
    if text and voice.text_reminder(chat, msg):
        return
    if text.startswith("/") and crm.handle_link(chat,text):
        return
    if text.startswith("/start "):
        text = "/start"
    if text.startswith("/") or text in (B_PIN, B_PARTNERS, B_TRENDS, B_APP, B_MAIN, B_HOME, B_CANCEL, B_STATS, B_POSTS, B_PLAN, B_HELP, B_SETTINGS,
                                         B_DASH, B_PAUSE, B_RESUME, B_LIMIT, B_ADD, B_AB, B_VIDEO, crm.MENU, crm.REPORT):
        return _command(chat, text)
    # An explicit partner handle takes precedence over every unfinished form.
    if text and crm.quick(chat, text):
        shorts.clear(chat)
        return
    if _waiting.get(chat)=="yt_slots":
        return shorts.slots(chat,text)
    if _waiting.get(chat)=="yt_description":
        return
    if memory.receive(chat,msg):
        return
    if chat in _waiting:
        if not text:
            return send("Пришлите текст или нажмите «Отмена».", chat)
        if _waiting[chat] == "crm":
            return crm.answer(chat, text)
        return {"limit": _set_limit, "add": _add_account, "videos": _video_edit}[_waiting[chat]](text, chat)
    if text in ("Партнёры","Партнеры","Pinterest","Тренды","Миниапп","Главное меню"):
        return _command(chat, text)
    _home(chat)


def _loop() -> None:
    offset = 0
    threading.Thread(target=voice.startup, daemon=True, name="voice-check").start()
    try:
        me = _call("getMe")
        db.set_state("tg_profile_app", "configured" if me.get("has_main_web_app") else "missing")
        hook = _call("getWebhookInfo").get("url", "")
        db.set_state("tg_me", me.get("username", ""))
        _bind_workspace(me)
        support.configure(me)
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
            updates = _call("getUpdates", offset=offset, timeout=support.poll_timeout(),
                            allowed_updates=["message", "callback_query", "my_chat_member", *support.UPDATES])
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
            # Drain incoming messages and operator replies before firing a timer.
            if not updates:
                support.dispatch_due()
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
