"""Telegram bot for Denis: stats, pause/resume, pins per day, A/B test, adding Pinterest accounts, error alerts.

Token and claim code live only in .env on the server (bash set-bot.sh). The bot answers one person: the
owner who opened it with /start <claim code>. A new claim code (running set-bot.sh again) resets the owner.
"""
import datetime as dt
import json
import logging
import re
import threading
import time

import httpx

from . import db
from .settings import env, load_config

log = logging.getLogger("pinbot.tg")
API = "https://api.telegram.org/bot{token}/{method}"

B_STATS, B_PAUSE, B_RESUME = "📊 Статистика", "⏸ Пауза", "▶️ Запуск"
B_LIMIT, B_ADD, B_AB, B_DASH = "🔢 Пинов в день", "➕ Аккаунт", "🎨 A/B-тест", "🔗 Дашборд"
B_VIDEO = "🎬 Видео-каналы"
KEYBOARD = {"keyboard": [[B_STATS, B_DASH], [B_PAUSE, B_RESUME], [B_LIMIT, B_AB], [B_ADD, B_VIDEO]],
            "resize_keyboard": True, "is_persistent": True}
_waiting: dict[str, str] = {}  # what the owner's next text message answers: "limit" or "add"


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
    return str(o.get("id", "")) if o.get("code") == env("TG_CLAIM_CODE").strip() else ""


def send(text: str, chat: str | None = None, **extra) -> None:
    chat = chat or owner()
    if not (token() and chat):
        return
    try:
        _call("sendMessage", chat_id=chat, text=text[:4000], disable_web_page_preview=True,
              reply_markup=extra.pop("reply_markup", KEYBOARD), **extra)
    except Exception:
        log.exception("telegram send failed")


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


def stats_text() -> str:
    from . import stats
    from .pipeline import _posts_today, daily_limit, night_count
    tz_name = load_config().get("timezone", "UTC")
    start = dt.datetime.combine(dt.date.today(), dt.time()).timestamp()
    lines = ["⏸ Публикация на паузе" if db.get_state("paused") == "1" else "▶️ Публикация идёт", ""]
    with db.conn() as c:
        for a in _accounts():
            done = _posts_today(c, a["id"])
            errs = c.execute("SELECT COUNT(*) FROM posts WHERE account_id=? AND status='error' AND created_at>=?",
                             (a["id"], start)).fetchone()[0]
            chans = a.get("sources") or [ch for (ch,) in c.execute("SELECT DISTINCT channel FROM photos")]
            left = c.execute(f"SELECT COUNT(*) FROM photos WHERE channel IN ({','.join('?' * len(chans))}) AND id NOT IN "
                             "(SELECT photo_id FROM posts WHERE account_id=? AND status='posted')",
                             (*chans, a["id"])).fetchone()[0] if chans else 0
            last = c.execute("SELECT created_at FROM posts WHERE account_id=? AND status='posted' "
                             "ORDER BY id DESC LIMIT 1", (a["id"],)).fetchone()
            when = ""
            if last:
                import zoneinfo
                when = dt.datetime.fromtimestamp(last[0], zoneinfo.ZoneInfo(tz_name)).strftime("%H:%M")
            lines.append(f"👤 {a['id']}: сегодня {done} из {daily_limit(a) + night_count(a)} пинов"
                         + (f", последний в {when}" if when else "") + (f", ошибок {errs}" if errs else ""))
            lines.append(f"   фото в запасе: {left}")
            from . import repins
            saved, rerr = repins.today(a["id"])
            if saved or rerr:
                lines.append(f"   сохранено чужих пинов: {saved}" + (f", ошибок {rerr}" if rerr else ""))
    week = stats.daily(7)
    if week:
        imp = sum(d["impressions"] for d in week); out = sum(d["outbound"] for d in week)
        sv = sum(d["saves"] for d in week); pins = sum(d["pins"] for d in week)
        ctr = f"{100 * out / imp:.2f}%" if imp else "—"
        lines += ["", f"За 7 дней: {pins} пинов, {imp} показов, {sv} сохранений, {out} переходов (CTR {ctr})"]
    ab = stats.by("variant", 7)
    if len(ab) > 1:
        from .overlay import HOOKS
        names = {"prompt": "Промпт на фото", "hook": "«Нейрофото»", **{k: f"«{v[1]}»" for k, v in HOOKS.items()}}
        lines += ["", "A/B-тест:"] + [f"  {names.get(v['name'], v['name'])}: {v['pins']} пинов, "
                                       f"{v['outbound']} переходов, CTR {v['ctr']}%" for v in ab]
    fm = stats.by("format", 7)
    if len(fm) > 1:
        lines += ["", "Формат:"] + [f"  {v['name']}: {v['pins']} пинов, {v['outbound']} переходов, CTR {v['ctr']}%"
                                    for v in fm]
    upd = db.get_state("stats_updated")
    if upd:
        lines += ["", f"Статистика Pinterest обновлена: {upd}"]
    return "\n".join(lines)


def dashboard_url() -> str:
    return f'{env("PUBLIC_BASE_URL").rstrip("/")}/{env("ADMIN_SECRET")}/dashboard'


# ---------- commands ----------

def _set_limit(text: str, chat: str) -> None:
    accs = [a["id"] for a in _accounts()]
    m = re.fullmatch(r"\s*(?:(\S+)\s+)?(\d{1,3})\s*", text)
    if not m:
        return send("Напишите число, например 80. Для одного из аккаунтов: alice_neuro 80", chat)
    acc, n = m.group(1) or (accs[0] if len(accs) == 1 else None), int(m.group(2))
    if acc is None:
        return send(f"Укажите аккаунт и число, например {accs[0]} 80. Аккаунты: {', '.join(accs)}", chat)
    if acc not in accs:
        return send(f"Нет аккаунта {acc}. Есть: {', '.join(accs)}", chat)
    if not 0 <= n <= 200:
        return send("Можно от 0 до 200 пинов в день.", chat)
    db.set_state(f"limit:{acc}", n)
    send(f"Готово: {acc} будет публиковать {n} пинов в день, равномерно с утра до ночи.", chat)


def _add_account(text: str, chat: str) -> None:
    name = text.strip().lower()
    if not re.fullmatch(r"[a-z0-9_]{3,30}", name):
        return send("Название латиницей, цифрами или _, от 3 до 30 символов. Например: second_acc", chat)
    if name in [a["id"] for a in _accounts()]:
        return send(f"Аккаунт {name} уже есть.", chat)
    from . import composio_publisher
    link = composio_publisher.connect_link(name)
    if not link.startswith("http"):
        return send(f"Не получилось создать ссылку: {link}", chat)
    send(f"1. Откройте ссылку и войдите в Pinterest-аккаунт «{name}» (лучше в браузере, где открыт именно он):\n"
         f"{link}\n\n2. Потом нажмите кнопку ниже.", chat,
         reply_markup={"inline_keyboard": [[{"text": "Готово, подключил", "callback_data": f"ready:{name}"}]]})


def _finish_add(name: str, chat: str) -> None:
    from . import composio_publisher
    try:
        ca, _ = composio_publisher.resolve({"composio_account": f"pinbot-{name}"})
    except Exception as e:
        return send(f"Пока не вижу подключения «{name}». Войдите по ссылке и нажмите кнопку ещё раз.\n{str(e)[:300]}",
                    chat)
    extra = json.loads(db.get_state("accounts_extra") or "[]")
    if name not in [a["id"] for a in extra]:
        extra.append({"id": name, "composio_account": f"pinbot-{name}", "max_per_day": 15})
        db.set_state("accounts_extra", json.dumps(extra))
    acc = next((a for a in _accounts() if a["id"] == name), {})
    send(f"✅ Аккаунт {name} подключён ({ca}). Он будет публиковать 15 пинов в день: новый аккаунт лучше "
         f"разгонять постепенно. Изменить: «{B_LIMIT}» → «{name} 30».\n"
         f"Фото из: {', '.join('@' + ch for ch in acc.get('sources', []))}\nСсылка в пинах: {acc.get('link')}", chat)


def _toggle_ab(chat: str) -> None:
    on = not any(w for a in _accounts() for k, w in (a.get("ab_test") or {}).items() if k != "prompt")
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
    chs = videos.channels()
    added, removed, bad = [], [], []
    for part in re.split(r"[\s,]+", text.strip()):
        if not part:
            continue
        name = videos.channel_name(part.lstrip("-"))
        if not name:
            bad.append(part)
        elif part.startswith("-"):
            if name in chs:
                chs.remove(name); removed.append(name)
        elif name not in chs:
            chs.append(name); added.append(name)
    videos.set_channels(chs)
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
    if chat.get("type") not in ("group", "supergroup") or who != owner():
        return
    if status in ("member", "administrator"):
        db.set_state("video_group", chat["id"]); db.set_state("video_group_title", chat.get("title", ""))
        send(f"Группа «{chat.get('title', '')}» подключена: буду присылать туда новые видео из каналов "
             f"(кнопка «{B_VIDEO}»).")
    elif status in ("left", "kicked") and str(chat["id"]) == str(db.get_state("video_group")):
        db.set_state("video_group", ""); send("Меня убрали из группы, видео больше не отправляю.")


_video_lock = threading.Lock()


def _publish_video(file_id: str, name: str, caption: str, chat: str) -> None:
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
        except Exception as e:
            return send(f"Не смог скачать видео «{name}»: {str(e)[:200]}. Видео больше 20 МБ бот скачать не может.",
                        chat)
        lines = []
        for acc in _accounts():
            try:
                pin = video_pins.publish(acc, path, caption)
                lines.append(f"✅ {acc['id']}: https://www.pinterest.com/pin/{pin}/")
            except Exception as e:
                lines.append(f"❌ {acc['id']}: {str(e)[:300]}")
        send(f"🎬 «{name}»\n" + "\n".join(lines), chat)


def handle(update: dict) -> None:
    if "my_chat_member" in update:
        return _group_added(update["my_chat_member"])
    if "callback_query" in update:
        q = update["callback_query"]
        chat = str(q["from"]["id"])
        try:
            _call("answerCallbackQuery", callback_query_id=q["id"])
        except Exception:
            pass
        if chat == owner() and q.get("data", "").startswith("ready:"):
            _finish_add(q["data"][6:], chat)
        return
    msg = update.get("message") or {}
    chat, text = str(msg.get("chat", {}).get("id", "")), (msg.get("text") or "").strip()
    if not chat or msg.get("chat", {}).get("type") != "private":
        return
    code = env("TG_CLAIM_CODE").strip()
    db.set_state("tg_last_message", f"{time.strftime('%H:%M:%S', time.gmtime())} UTC: "
                 + ("owner" if chat == owner() else "start" if text.startswith("/start") else "other"))
    if not owner():
        # Not linked yet: the code from the start link, or sent as a plain message, links the bot to this chat.
        if code and code in text:
            db.set_state("tg_owner", json.dumps({"id": chat, "code": code}))
            send("Привет! Я управляю автопостингом в Pinterest. Кнопки внизу.\n\n" + stats_text(), chat)
        else:
            send("Чтобы привязать бота, пришлите мне код. Его покажет команда на сервере:\n"
                 "grep TG_CLAIM_CODE /opt/pinbot/.env\n(код — всё после знака =)", chat,
                 reply_markup={"remove_keyboard": True})
        return
    if chat != owner():
        return  # strangers get no answer
    vid = msg.get("video") or (msg.get("document") if str((msg.get("document") or {}).get("mime_type", ""))
                                .startswith("video/") else None)
    if vid:
        name = vid.get("file_name") or f"видео {vid.get('duration', '')} с"
        send(f"Принял «{name}». Публикую видео-пином на все аккаунты ({len(_accounts())}), это займёт 1–3 минуты.",
             chat)
        threading.Thread(target=_publish_video, args=(vid["file_id"], name, msg.get("caption") or "", chat),
                         daemon=True).start()
        return
    if text in (B_STATS, "/stats"):
        _waiting.pop(chat, None); send(stats_text(), chat)
    elif text in (B_PAUSE, "/pause"):
        db.set_state("paused", "1"); send("⏸ Публикация на паузе. Нажмите «Запуск», чтобы продолжить.", chat)
    elif text in (B_RESUME, "/resume"):
        db.set_state("paused", "0"); send("▶️ Публикация продолжается.", chat)
    elif text in (B_DASH, "/dashboard"):
        send(f"Дашборд (ссылка только для вас, не пересылайте):\n{dashboard_url()}", chat)
    elif text in (B_AB, "/ab"):
        _toggle_ab(chat)
    elif text in (B_LIMIT, "/limit"):
        _waiting[chat] = "limit"
        cur = ", ".join(f"{a['id']}: {__import__('pinbot.pipeline', fromlist=['x']).daily_limit(a)}" for a in _accounts())
        send(f"Сейчас: {cur}.\nСколько пинов в день? Напишите число"
             + ("" if len(_accounts()) == 1 else " с названием аккаунта, например alice_neuro 80") + ".", chat)
    elif text in (B_ADD, "/add"):
        _waiting[chat] = "add"
        send("Как назвать новый аккаунт? Латиницей, например second_acc.", chat)
    elif text in (B_VIDEO, "/videos"):
        _video_menu(chat)
    elif _waiting.get(chat) == "videos":
        _waiting.pop(chat); _video_edit(text, chat)
    elif _waiting.get(chat) == "limit":
        _waiting.pop(chat); _set_limit(text, chat)
    elif _waiting.get(chat) == "add":
        _waiting.pop(chat); _add_account(text, chat)
    elif text.startswith("/start"):
        send(stats_text(), chat)
    else:
        send("Выберите действие кнопкой внизу.", chat)


def _loop() -> None:
    offset = 0
    try:
        me = _call("getMe")
        hook = _call("getWebhookInfo").get("url", "")
        db.set_state("tg_me", me.get("username", ""))
        if hook:  # another service receives this bot's messages; getUpdates would fail
            db.set_state("tg_error", f"webhook set: {hook.split('/')[2] if '//' in hook else hook}"[:200])
    except Exception as e:
        db.set_state("tg_error", f"start: {e}"[:200])
    while True:
        try:
            updates = _call("getUpdates", offset=offset, timeout=50, allowed_updates=["message", "callback_query", "my_chat_member"])
            db.set_state("tg_error", "")
            for u in updates:
                offset = u["update_id"] + 1
                try:
                    handle(u)
                except Exception:
                    log.exception("telegram update failed")
        except Exception as e:
            log.warning("telegram polling: %s", e)
            db.set_state("tg_error", str(e)[:200])
            time.sleep(10)


def start() -> None:
    if token():
        threading.Thread(target=_loop, daemon=True, name="telegram").start()
        log.info("telegram bot started")
