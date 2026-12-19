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
B_DZEN = "📰 Дзен"
KEYBOARD = {"keyboard": [[B_STATS, B_DASH], [B_PAUSE, B_RESUME], [B_LIMIT, B_AB], [B_ADD, B_DZEN]],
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
    from . import showcase
    ch = showcase.channel()
    if ch.get("id"):
        done, lim = showcase.today()
        lines.append(f"📰 Витрина {('@' + ch['username']) if ch.get('username') else ch.get('title', '')} → Дзен: "
                     f"сегодня {done} из {lim}" + ("" if showcase.settings()["enabled"] else " (выключена)"))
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
    d = re.fullmatch(r"\s*(?:дзен|витрина|showcase)\s+(\d{1,3})\s*", text.lower())
    if d:
        db.set_state("limit:showcase", min(int(d.group(1)), 100))
        return send(f"Готово: в канал-витрину (и Дзен) будет уходить {min(int(d.group(1)), 100)} постов в день.", chat)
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


DZEN_STEPS = ("Как подключить Дзен (один раз):\n"
              "1. dzen.ru → войдите → «Создать канал», если его ещё нет.\n"
              "2. Студия Дзена → Настройки канала → «Кросспостинг» → Telegram → скопируйте код доступа.\n"
              "3. Добавьте @zen_sync_bot администратором в канал-витрину.\n"
              "4. Откройте @zen_sync_bot в личке и отправьте ему код.\n"
              "После этого каждый пост витрины сам появится в Дзене (фото + текст = статья).")


def _dzen_menu(chat: str) -> None:
    from . import showcase
    ch, s = showcase.channel(), showcase.settings()
    if not ch.get("id"):
        return send("Канал-витрина ещё не подключён.\n\n"
                    "1. Создайте публичный канал в Telegram (например «Промпты для нейрофото»).\n"
                    f"2. Добавьте меня (@{db.get_state('tg_me') or 'этого бота'}) администратором с правом "
                    "«Публикация сообщений».\nЯ сам увижу канал и напишу сюда.\n\n" + DZEN_STEPS, chat)
    done, lim = showcase.today()
    name = ("@" + ch["username"]) if ch.get("username") else ch.get("title", "")
    warn = "" if ch.get("username") else ("\n⚠️ Канал закрытый: Дзен работает только с публичными каналами. "
                                          "Сделайте его публичным в настройках канала.")
    on = s["enabled"]
    send(f"📰 Витрина: {name}\nАвтопостинг: {'включён' if on else 'выключен'}, {lim} постов в день "
         f"с {s['window'][0]} до {s['window'][1]}, сегодня {done}.\nСсылка в постах: {s['link']}{warn}\n\n"
         f"Сколько постов в день: «{B_LIMIT}» → «дзен 20».\n\n" + DZEN_STEPS, chat,
         reply_markup={"inline_keyboard": [
             [{"text": "🧪 Опубликовать один пост сейчас", "callback_data": "showcase:test"}],
             [{"text": "⏸ Выключить автопостинг" if on else "▶️ Включить автопостинг",
               "callback_data": "showcase:off" if on else "showcase:on"}]]})


def _showcase_action(action: str, chat: str) -> None:
    from . import showcase
    if action == "test":
        res = showcase.post_once(force=True)
        if res["status"] == "posted":
            send("✅ Пост опубликован в витрине. Если Дзен уже подключён, он появится там в течение нескольких минут "
                 "(первый раз Дзен может проверять дольше).", chat)
        elif res["status"] == "preview":
            send("Публикация на сервере выключена (live: false), поэтому пост не отправлен. Вот его текст:\n\n"
                 + res.get("caption", ""), chat)
        else:
            send({"no_channel": "Сначала добавьте меня администратором в канал.",
                  "no_new_photos": "Нет фото, которые ещё не публиковались в витрине."}.get(
                res["status"], f"Не получилось: {res.get('error') or res['status']}"), chat)
    elif action in ("on", "off"):
        db.set_state("showcase_on", "1" if action == "on" else "0")
        send("▶️ Автопостинг в витрину включён." if action == "on" else "⏸ Автопостинг в витрину выключен.", chat)


def _chat_member(upd: dict) -> None:
    """The owner added or removed the bot as a channel admin: remember the channel as the showcase."""
    chat, who = upd.get("chat", {}), str(upd.get("from", {}).get("id", ""))
    if chat.get("type") != "channel" or not owner():
        return
    from . import showcase
    new = upd.get("new_chat_member", {})
    if new.get("status") == "administrator":
        if who != owner():
            return
        can_post = bool(new.get("can_post_messages"))
        showcase.remember_channel(chat, can_post)
        name = ("@" + chat["username"]) if chat.get("username") else chat.get("title", "")
        if not can_post:
            return send(f"Вижу канал {name}, но у меня нет права «Публикация сообщений». Включите его в правах "
                        "администратора.")
        send(f"✅ Канал {name} подключён как витрина. Теперь подключите Дзен: кнопка «{B_DZEN}».")
    elif new.get("status") in ("left", "kicked", "member", "restricted") and \
            str(showcase.channel().get("id")) == str(chat.get("id")):
        db.set_state("showcase_channel", "")
        send("Меня убрали из админов канала-витрины, публикация туда остановлена.")


def handle(update: dict) -> None:
    if "my_chat_member" in update:
        return _chat_member(update["my_chat_member"])
    if "callback_query" in update:
        q = update["callback_query"]
        chat = str(q["from"]["id"])
        try:
            _call("answerCallbackQuery", callback_query_id=q["id"])
        except Exception:
            pass
        if chat == owner() and q.get("data", "").startswith("ready:"):
            _finish_add(q["data"][6:], chat)
        elif chat == owner() and q.get("data", "").startswith("showcase:"):
            _showcase_action(q["data"][9:], chat)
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
    elif text in (B_DZEN, "/dzen"):
        _waiting.pop(chat, None); _dzen_menu(chat)
    elif text in (B_ADD, "/add"):
        _waiting[chat] = "add"
        send("Как назвать новый аккаунт? Латиницей, например second_acc.", chat)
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
