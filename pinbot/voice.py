"""Voice shortcuts in owner DMs only. No shell, model tools or customer messages."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import datetime as dt
from html import escape
import re
import secrets
from threading import Lock
import time

from . import crm, db, speech, telegram_bot as tg

_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tinyasr")
_lock = Lock()
_busy = set()
_confirm = {}
_edits = {}
_ready = False
_error = None

HELP = ("<b>🎙 Голосовое управление</b>\n\n"
        "Пришли голосовое до 90 секунд прямо в этот чат. Можно начать с «Джарвис».\n\n"
        "<b>Обзор</b>\n«Статистика Пинтерест за неделю»\n«Покажи последние пины»\n"
        "«Открой тренды»\n«Покажи сводку по партнёрам»\n«Кому сегодня нужно написать?»\n\n"
        "<b>Личное</b>\n«Напомни написать Даше завтра в 10»\n"
        "«Напомни через 15 минут проверить видео»\n«Мои напоминания»\n\n"
        "<b>Контент</b>\n«Напиши промпт для видео» и описание сцены.\n\n"
        "<i>Напоминания и пауза или запуск автопостинга требуют подтверждения. "
        "Речь распознаётся на сервере Джарвиса.</i>")


def startup():
    global _ready, _error
    try:
        speech.check()
        _ready, _error = True, None
    except Exception as exc:
        _ready, _error = False, type(exc).__name__


def diagnostics():
    return {"ready": _ready, "engine": "TinyASR", "language": "ru",
            "max_seconds": speech.SECONDS, "flexible_time": True, "error": _error}


def help_screen(chat):
    tg._screen(chat, None, HELP, [[{"text":"Мои напоминания","callback_data":"voice:list"}],
                                  [tg.main_button()]], parse_mode="HTML")


def receive(chat, msg):
    owner = tg.workspace(chat)
    if (not owner or msg.get("chat", {}).get("type") != "private"
            or str(msg["chat"].get("id")) != chat or str((msg.get("from") or {}).get("id")) != chat
            or msg.get("business_connection_id") or msg.get("sender_business_bot")):
        return
    if any(k in msg for k in ("forward_origin", "forward_date", "forward_from", "via_bot", "is_automatic_forward")):
        return tg.send("Для команды запиши своё голосовое в этом чате.", chat)
    voice = msg["voice"]
    if not voice.get("file_id") or voice.get("duration", 0) > speech.SECONDS or voice.get("file_size",0) > speech.LIMIT:
        return tg.send("Запиши голосовое до 90 секунд и 4 МБ.", chat)
    with _lock:
        if chat in _busy:
            busy = True
        else:
            busy = False
            _busy.add(chat)
            _confirm.pop(chat, None)
            _edits.pop(chat, None)
    if busy:
        return tg.send("Ещё распознаю предыдущее голосовое. Повтори после ответа.", chat)
    _executor.submit(_process, owner, chat, voice["file_id"])


def _process(owner, chat, file_id):
    global _ready, _error
    try:
        if not owner or tg.workspace(chat) != owner:
            return
        text = speech.transcribe(speech.download(file_id))
        _ready, _error = True, None
        if tg.workspace(chat) == owner:
            route(chat, owner, text)
    except Exception as exc:
        _error = type(exc).__name__
        if owner and tg.workspace(chat) == owner:
            tg.send("Не удалось обработать голосовое. Повтори короче или выбери команду в /voice.", chat)
    finally:
        with _lock:
            _busy.discard(chat)


# Match the entire utterance. An unsupported request is only a transcript.
_PIN = r"(?:п[ие]нт[еи]р[еи]ст[аеу]?|пинтере[сз]|пинтерестом|pinterest|пятирест|по интерес)"
_WEEK = r"(?: за (?:неделю|(?:последние )?(?:7|семь) дней))?"
_READ = {
    "stats": rf"(?:(?:статистик[ау]|аналитик[ау]|показатели)(?: (?:по |в )?(?:{_PIN}|пин(?:ов|ам|ы)|публикациям))?|{_PIN} (?:статистик[ау]|аналитик[ау])){_WEEK}",
    "posts": r"(?:последние |мои )?(?:пины|публикации)|последние пина",
    "schedule": rf"(?:(?:сейчас )?расписание|график)(?: (?:пинов|публикаций|постинга|{_PIN}))?",
    "pinterest": rf"{_PIN}(?: обзор)?",
    "partners": r"(?:все |всех |моих |список )?(?:партнеры|партнеров|контакты|контактов|срм|crm)",
    "trends": r"(?:(?:новые|свежие|последние) )?(?:видео ?)?тр[еи]нды|популярные видео",
    "tasks": r"(?:мои |все |список )?(?:задачи|дела|задач|дел)(?: по партнерам)?",
    "summary": r"(?:сводк[ау]|отчет|задачи|дела)(?: по партнерам| за сегодня)? на сегодня|сводк[ау](?: по партнерам| за сегодня)?|кому(?: мне| я должен| я должна)?(?: сегодня)?(?: нужно| надо| стоит)? (?:написать|напомнить)(?: сегодня)?",
    "support": r"(?:поддержк[ау]|обращения)(?: клиентов)?",
    "menu": r"(?:главное )?меню|обзор",
    "app": r"мини ?(?:апп?|приложение)|дашборд",
    "voice": r"(?:голосовые )?команды|помощь|что ты умеешь",
    "reminders": r"(?:мои |личные )?напоминания",
}
_CHANGES = {
    "pause": r"(?:(?:поставь|поставить) на паузу|приостанови|останови) (?:автопостинг|публикации|постинг)(?: в пинтерест)?|поставь (?:автопостинг|публикации|пинтерест) на паузу",
    "resume": r"(?:запусти|возобнови|продолжи|включи) (?:автопостинг|публикации|постинг)(?: в пинтерест)?",
}
_PREFIX = r"^(?:эй[\s,]+)?(?:(?:джарвис|жарвис|jarvis)[\s,.:!–—-]+)?(?:пожалуйста[\s,]+)?"
_PROMPT = re.compile(r"(?:(?:напиши|подготовь|создай|составь|сделай)(?: мне)? )?"
                     r"(?:(?:видео ?)?промп?т|пром(?=,? для видео)),?(?: для (?:видео|ролика|генерации видео|seedance|сиданс))?"
                     r"(?:[\s.,:!—–-]+)(.{3,})", re.I)


def intent(text):
    raw = re.sub(_PREFIX, "", text.strip(), flags=re.I)
    if m := _PROMPT.fullmatch(raw):
        return "prompt", m[1].strip()
    if m := re.fullmatch(r"(?:напомни(?: мне)?|поставь(?: мне)? напоминание|создай напоминание)[\s,.:!–—-]+(.+)", raw, re.I):
        return "remind", m[1]
    normal = " ".join(re.sub(r"[!.,?:;…—–-]+", " ", raw.casefold().replace("ё","е")).split())
    normal = normal.removesuffix(" пожалуйста")
    for cmd, pattern in _CHANGES.items():
        if re.fullmatch(pattern, normal):
            return cmd, ""
    normal = re.sub(r"^(?:(?:покажи|показать|открой|открыть|дай|выведи|сделай|расскажи|пришли|скинь)(?: мне)? |как(?:ие|ое|ая) (?:у меня )?)(?:пожалуйста )?", "", normal)
    for cmd, pattern in _READ.items():
        if re.fullmatch(pattern, normal):
            return cmd, ""
    return "", ""


_NUMBERS = ("ноль один два три четыре пять шесть семь восемь девять десять одиннадцать "
            "двенадцать тринадцать четырнадцать пятнадцать шестнадцать семнадцать восемнадцать "
            "девятнадцать двадцать").split()
_NUM = {word:str(n) for n,word in enumerate(_NUMBERS)}
_NUM.update(одну="1", две="2", тридцать="30", сорок="40", пятьдесят="50")


_DAY = re.compile(r"\b(сегодня|завтра|послезавтра)\b", re.I)
_CLOCK = re.compile(r"\bв\s+(?P<h>\d{1,2}|\w+)(?::(?P<m>\d\d))?(?![:\d])"
                    r"(?: час(?:а|ов)?)?(?: (?P<period>утра|вечера|дня|ночи))?\b", re.I)
_RELATIVE = re.compile(r"\bчерез\s+(?:(\w+)\s+)?(минуту|минуты|минут|час|часа|часов|день|дня|дней|полчаса)\b", re.I)
_DELIMS = " .,!?;:—–-"


def _body(raw, fields):
    # Remove only recognized spans. Keep punctuation and names in the task intact.
    parts, start = [], 0
    for field in sorted(fields, key=lambda x:x.start()):
        parts.append(raw[start:field.start()].strip(_DELIMS))
        start = field.end()
    parts.append(raw[start:].strip(_DELIMS))
    task = " ".join(part for part in parts if part)
    if (not task or not re.search(r"[^\W\d_]", task) or
            re.match(r"\d|(?:один|два|три|тридцать|пятнадцать|или|и|не|кроме|до|после|примерно|через|в)\b",task,re.I)
            or re.search(r"\b(?:не|или|и|а|через|около|до|после|к|примерно|вместо|раньше|позже)$",task,re.I)
            or re.search(r"\b(?:через|сегодня|завтра|послезавтра|утра|вечера|ночи|часов|минут)\b|\d+:\d+",task,re.I)):
        return None
    return task


def reminder(raw, now):
    """Extract one explicit time, independent of where the task occurs."""
    raw = re.sub(r"\bпосле завтра\b", "послезавтра", " ".join(raw.split()), flags=re.I)
    raw = raw.strip(_DELIMS)
    days = list(_DAY.finditer(raw))
    clocks = [m for m in _CLOCK.finditer(raw)
              if m["h"].isdecimal() or m["h"].lower() in _NUM]
    relative = list(_RELATIVE.finditer(raw))
    if len(relative)==1 and not days and not clocks:
        match = relative[0]
        task = _body(raw, [match])
        if not task:
            return None
        value, unit = (s.lower() if s else "" for s in match.groups())
        if unit=="полчаса" and not value:
            minutes = 30
        else:
            number = _NUM.get(value, value or ("1" if unit in ("минуту","час","день") else ""))
            if not number.isdecimal() or len(number)>5 or unit=="полчаса":
                return None
            minutes = int(number) * (1 if unit.startswith("мин") else 60 if unit.startswith("час") else 1440)
        if 1 <= minutes <= 43200:
            return now+dt.timedelta(minutes=minutes), task
        return None
    if len(days)!=1 or len(clocks)!=1 or relative:
        return None
    day, clock = days[0], clocks[0]
    if re.match(r"\s+(?:\d|тридцать|сорок|пятьдесят|пятнадцать|двадцать|или\b)",raw[clock.end():],re.I):
        return None
    task = _body(raw, [day, clock])
    if not task:
        return None
    hour = clock["h"].lower()
    h, m = int(_NUM.get(hour,hour)), int(clock["m"] or 0)
    if period:=clock["period"]:
        if not 1 <= h <= 12:
            return None
        h = h%12 + (12 if period.lower() in ("вечера","дня") else 0)
    if h>23 or m>59:
        return None
    due = (now+dt.timedelta(days=("сегодня","завтра","послезавтра").index(day[0].lower()))).replace(
        hour=h, minute=m, second=0, microsecond=0)
    return (due,task) if due>now else None


def route(chat, owner, text, *, dictated=True):
    if not text:
        return tg.send("Не расслышал. Попробуй сказать чуть длиннее, например «Открой тренды».", chat)
    cmd, arg = intent(text)
    if cmd == "prompt" and len(arg) <= 2900:
        prompt = (arg.rstrip(".") + ".\n\nСохрани внешность героя и детали окружения во всех кадрах. "
                  "Передай вес и инерцию движений, согласуй тени и отражения с источниками света. "
                  "Без мерцания, скачков позы и искажений рук и лица.")
        return tg.send("<b>🎬 Черновик видеопромпта</b>\n<i>По локальному шаблону</i>\n\n<pre>"
                       +escape(prompt)+"</pre>",chat,parse_mode="HTML")
    if cmd in _CHANGES or cmd == "remind":
        due, body = 0, ""
        if cmd == "remind":
            parsed = reminder(arg, crm.now())
            if not parsed or not 1 <= len(parsed[1]) <= 400:
                return tg.send("Не понял срок или задачу. Например, «Напомни написать Даше завтра в 10» "
                               "или «Напомни через 15 минут проверить видео». Время московское.", chat)
            when, body = parsed
            due = int(when.timestamp())
            # A Russian homophone in short dictated tasks. Suggest only in the isolated
            # task, flag it visibly, and never change typed names or send a message.
            note = ""
            if dictated and body.casefold() in ("написать даже","написать даша"):
                note = f"\n\n<i>Услышал «{escape(body)}». Проверь имя.</i>"
                body = "написать Даше"
            preview = f"<b>⏰ {crm.pretty(due)} мск</b>\n\n{escape(body)}{note}"
        else:
            preview = ("Приостановить" if cmd=="pause" else "Возобновить") + " автопостинг во всех аккаунтах Pinterest?"
        key = secrets.token_hex(8)
        with _lock:
            _confirm[chat] = (key, owner, time.monotonic()+300, cmd, due, body)
        rows = [[("Подтвердить","voice:yes:"+key),("Отмена","voice:no:"+key)]]
        if cmd == "remind":
            rows.append([("Исправить время или текст","voice:edit:"+key)])
        return tg.send(preview, chat, parse_mode="HTML", reply_markup=tg._inline(*rows))
    if cmd == "reminders":
        return reminders(chat)
    if cmd in _READ:
        # A read-only shortcut must not discard an unfinished partner form or video confirmation.
        if cmd=="partners" and chat in crm.forms:
            return crm.listing(chat,"all",0)
        return tg._command(chat, "/"+cmd, keep_input=True)
    tg.send("<b>🎙 Расшифровка</b>\n\n"+escape(text[:2200])+
            "\n\n<i>Команду не распознал. Ничего не изменил.</i>\n/voice — примеры",
            chat,parse_mode="HTML")


@contextmanager
def database():
    with closing(db.conn()) as c, c:
        c.execute("""CREATE TABLE IF NOT EXISTS voice_reminders(
                 id TEXT PRIMARY KEY, workspace TEXT NOT NULL, chat TEXT NOT NULL, due INTEGER NOT NULL,
                 body TEXT NOT NULL, lease INTEGER DEFAULT 0)""" )
        yield c


def cancel(chat):
    with _lock:
        _confirm.pop(chat, None)
        _edits.pop(chat, None)


def text_reminder(chat, msg):
    """Accept an explicit personal reminder or the scoped reply to our correction prompt."""
    owner = tg.workspace(chat)
    text = (msg.get("text") or "").strip()
    if not owner or not text or str((msg.get("from") or {}).get("id")) != chat:
        return False
    if (msg.get("chat", {}).get("type") != "private" or str(msg["chat"].get("id")) != chat
            or any(k in msg for k in ("business_connection_id", "sender_business_bot", "forward_origin",
                                       "forward_date", "forward_from", "via_bot", "is_automatic_forward"))):
        return False
    origin = msg.get("reply_to_message") or {}
    if origin.get("text", "").startswith("Поправь напоминание"):
        with _lock:
            edit = _edits.get(chat)
            valid = edit and edit[:2] == (owner,origin.get("message_id")) and edit[2]>time.monotonic()
            if valid:
                _edits.pop(chat)
        if not valid:
            tg.send("Запрос устарел. Начни заново со слова «Напомни».", chat)
            return True
        if text.casefold() in ("/cancel","отмена"):
            tg.send("Отменено.",chat)
            return True
        if intent(text)[0]!="remind":
            text = "Напомни " + text
    elif (origin or text.startswith("/") or chat in tg._waiting or chat in tg._pending
          or intent(text)[0]!="remind"):
        return False
    cancel(chat)
    route(chat,owner,text,dictated=False)
    return True


def click(chat, value, mid):
    owner = tg.workspace(chat)
    if not owner:
        return
    if value == "list":
        return reminders(chat,mid)
    action, _, key = value.partition(":")
    if action == "remove":
        with database() as c:
            c.execute("DELETE FROM voice_reminders WHERE id=? AND workspace=? AND chat=? AND lease=0",
                      (key,owner,chat))
        return reminders(chat, mid)
    if action not in ("yes","no","edit"):
        return
    with _lock:
        pending = _confirm.get(chat)
        if not pending or pending[:2] != (key,owner):
            pending = None
        else:
            _confirm.pop(chat)
    if not pending or time.monotonic() > pending[2]:
        message = "Кнопка устарела. Ничего не изменил."
    elif action == "edit" and pending[3]=="remind":
        prompt = tg._call("sendMessage", chat_id=chat, protect_content=True,
                          text="Поправь напоминание — пришли задачу и срок целиком. "
                               "Например, «Написать Даше завтра в 10».",
                          reply_markup={"force_reply":True,"input_field_placeholder":"Что сделать и когда"})
        with _lock:
            _edits[chat] = (owner, prompt["message_id"], time.monotonic()+300)
        return
    elif action != "yes":
        message = "Отменено."
    else:
        cmd, due, body = pending[3:]
        if cmd in _CHANGES:
            return tg._command(chat, "/"+cmd, mid, keep_input=True)
        if due <= time.time():
            message = "Выбранное время уже прошло. Запиши новую команду."
        else:
            with database() as c:
                c.execute("INSERT INTO voice_reminders(id,workspace,chat,due,body) VALUES(?,?,?,?,?)",
                          (key,owner,chat,due,body))
            message = f"<b>Напомню {crm.pretty(due)} мск</b>\n{escape(body)}"
    tg._screen(chat,mid,message,[[{"text":"Мои напоминания","callback_data":"voice:list"}],
                                 [tg.main_button()]],parse_mode="HTML")


def reminders(chat, mid=None):
    with database() as c:
        rows = c.execute("""SELECT * FROM voice_reminders WHERE workspace=? AND chat=?
                            ORDER BY due LIMIT 11""",(tg.workspace(chat),chat)).fetchall()
    lines = ["<b>⏰ Мои напоминания</b>", "<i>Московское время</i>"]
    buttons = []
    for i, row in enumerate(rows[:10], 1):
        lines.extend(["", f"<b>{i}. {crm.pretty(row['due'])}</b>", escape(row['body'][:60])+("…" if len(row['body'])>60 else "")])
        if not row["lease"]:
            buttons.append([{"text":f"Убрать №{i} · {row['body'][:20]}", "callback_data":"voice:remove:"+row['id']}])
    if len(rows)>10:
        lines.append("\nПоказаны ближайшие 10.")
    if not rows:
        lines.append("\nСписок пуст. Скажи «Напомни завтра в 12 проверить публикацию».")
    tg._screen(chat,mid,"\n".join(lines),buttons+[[tg.main_button()]],parse_mode="HTML")


def tick():
    """Only deliver a confirmed reminder to its original, still authorized private chat."""
    now = int(time.time())
    with _lock:
        for store in (_confirm, _edits):
            for chat, pending in list(store.items()):
                if pending[2] <= time.monotonic():
                    store.pop(chat)
    with database() as c:
        c.execute("DELETE FROM voice_reminders WHERE due<?",(now-86400,))
        rows = c.execute("SELECT * FROM voice_reminders WHERE due<=? AND lease<=? ORDER BY due LIMIT 8",
                         (now,now)).fetchall()
    for r in rows:
        if tg.workspace(r["chat"]) != r["workspace"]:
            continue
        with database() as c:
            if not c.execute("UPDATE voice_reminders SET lease=? WHERE id=? AND lease<=?",
                             (now+300,r["id"],now)).rowcount:
                continue
        try:
            tg._call("sendMessage", chat_id=r["chat"], text="⏰ Напоминание\n\n"+r["body"],
                     protect_content=True, link_preview_options={"is_disabled":True})
        except Exception:
            continue
        with database() as c:
            c.execute("DELETE FROM voice_reminders WHERE id=?",(r["id"],))

