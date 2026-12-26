"""Private Telegram Business inbox. An operator only sees their own connected chats."""
from contextlib import closing, contextmanager
from html import escape
import re
import secrets
import time

from . import db

UPDATES = ("business_connection", "business_message", "edited_business_message",
           "deleted_business_messages")
DAY = 86400
ACK = ("Здравствуйте! Я Джарвис, помощник Soul support. Сообщение получено. "
       "Если вы ещё не описали вопрос, напишите, пожалуйста, с чем нужна помощь.")
SCHEMA = """
CREATE TABLE IF NOT EXISTS support_links (
    uid TEXT PRIMARY KEY, workspace TEXT NOT NULL, conn TEXT UNIQUE NOT NULL,
    enabled INTEGER NOT NULL, reply INTEGER NOT NULL, mode TEXT NOT NULL,
    created INTEGER NOT NULL, revision TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS support_chats (
    conn TEXT NOT NULL, peer INTEGER NOT NULL, mid INTEGER NOT NULL, stamp INTEGER NOT NULL,
    ticket TEXT UNIQUE NOT NULL, title TEXT NOT NULL, excerpt TEXT NOT NULL, draft TEXT NOT NULL,
    state TEXT NOT NULL, last_auto INTEGER NOT NULL DEFAULT 0, manual INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (conn,peer));
CREATE INDEX IF NOT EXISTS support_expiry ON support_chats(stamp);
CREATE TABLE IF NOT EXISTS support_rules (
    uid TEXT NOT NULL, workspace TEXT NOT NULL, rule TEXT UNIQUE NOT NULL,
    question TEXT NOT NULL, answer TEXT NOT NULL, PRIMARY KEY (uid,workspace,question));
CREATE TABLE IF NOT EXISTS support_hits (
    conn TEXT NOT NULL, peer INTEGER NOT NULL, rule TEXT NOT NULL, stamp INTEGER NOT NULL,
    PRIMARY KEY (conn,peer,rule));
"""
# Only a direct reply to the matching ForceReply prompt can change a draft.
_prompts = {}
_invite = None


def scope(uid):
    """A dedicated support account gets its own inbox, never workspace access."""
    from . import telegram_bot as tg
    workspace = tg.workspace(uid)
    if workspace:
        return workspace
    owner = tg.owner()
    if owner and db.get_state("support_operator:" + owner) == uid:
        return owner
    return ""


def pair(uid, text):
    global _invite
    from . import telegram_bot as tg
    if scope(uid):
        return menu(uid)
    if not _invite:
        return
    owner, expires, code = _invite
    if (owner != tg.owner() or expires < time.monotonic() or
            not secrets.compare_digest(text.encode(), ("/start support_" + code).encode())):
        return
    _invite = None
    db.set_state("support_operator:" + owner, uid)
    menu(uid)


@contextmanager
def database():
    with closing(db.conn()) as c:
        c.executescript(SCHEMA)
        with c:
            yield c


def purge():
    with database() as c:
        c.execute("DELETE FROM support_chats WHERE stamp<=?", (int(time.time()) - DAY,))
        c.execute("DELETE FROM support_hits WHERE stamp<=?", (int(time.time()) - DAY,))


def configure(me):
    """Enable just the business capability, once, on Jarvis. Respect later manual changes."""
    if me.get("username", "").lower() != "ai_helppbot":
        return
    from . import telegram_bot as tg
    key = "support_setup:" + str(me.get("id"))
    ready = bool(me.get("can_connect_to_business"))
    if not ready and not db.get_state(key):
        try:
            tg._call("setMySettings", can_connect_to_business=True)
            ready = bool(tg._call("getMe").get("can_connect_to_business"))
        except Exception:
            ready = False
    db.set_state(key, 1)
    db.set_state("support_capable", int(ready))


def diagnostics():
    from . import telegram_bot as tg
    with database() as c:
        row = c.execute("SELECT COUNT(*),SUM(reply) FROM support_links WHERE workspace=? AND enabled=1",
                        (tg.owner(),)).fetchone()
    return dict(ready=db.get_state("support_capable") == "1", connected=row[0],
                reply_enabled=row[1] or 0, error=db.get_state("support_error") or None)


def _token():
    return secrets.token_hex(8)


def _link(uid):
    workspace = scope(uid)
    if not workspace:
        return None
    with database() as c:
        return c.execute("SELECT * FROM support_links WHERE uid=? AND workspace=?",
                         (uid, workspace)).fetchone()


def _rights(info):
    return bool((info.get("rights") or {}).get("can_reply", info.get("can_reply", False)))


def _connection(info, notify=True):
    uid = str(info["user"]["id"])
    workspace = scope(uid)
    if not workspace or str(info.get("user_chat_id")) != uid or not info.get("id"):
        return
    enabled, reply = bool(info.get("is_enabled")), _rights(info)
    created = int(info["date"])
    old = _link(uid)
    if old and old["created"] > created:
        return
    same = old and old["conn"] == info["id"]
    mode = old["mode"] if same and enabled and old["enabled"] else "draft"
    if not reply and mode != "off":
        mode = "draft"
    with database() as c:
        if old and (not same or not enabled):
            c.execute("DELETE FROM support_chats WHERE conn=?", (old["conn"],))
        c.execute("INSERT OR REPLACE INTO support_links VALUES(?,?,?,?,?,?,?,?)",
                  (uid, workspace, info["id"], enabled, reply, mode, created, _token()))
    db.set_state("support_capable", 1)
    if notify:
        menu(uid)


def _resolve(conn):
    from . import telegram_bot as tg
    with database() as c:
        row = c.execute("SELECT * FROM support_links WHERE conn=?", (conn,)).fetchone()
    if not row:
        # A connection event may have arrived before the current getUpdates filter.
        info = tg._call("getBusinessConnection", business_connection_id=conn)
        if info.get("id") != conn or not info.get("is_enabled"):
            return None
        _connection(info, notify=False)
        row = _link(str(info["user"]["id"]))
    if (row and row["conn"] == conn and row["enabled"] and
            scope(row["uid"]) == row["workspace"]):
        return row


def _button(text, action):
    return {"text": text, "callback_data": "helpdesk:" + action}


def _screen(uid, mid, text, rows):
    from . import telegram_bot as tg
    if mid:
        return tg._screen(uid, mid, text, rows, parse_mode="HTML")
    tg.send(text, uid, reply_markup={"inline_keyboard": rows}, parse_mode="HTML", protect_content=True)


def _reply_draft(text, media):
    if media and not text:
        return "Здравствуйте! Уточните, пожалуйста, с каким вопросом связано вложение."
    if re.search(r"оплат|плат[её]ж|списал|чек|возврат|верните", text, re.I):
        return ("Здравствуйте! Уточните, пожалуйста, дату, сумму и сервис, в котором прошла оплата. "
                "Не отправляйте реквизиты карты, пароли и коды подтверждения.")
    if re.search(r"ошиб|не работа|не открыв|не получ|завис|не груз|не могу", text, re.I):
        return ("Здравствуйте! Подскажите, на каком шаге возникла проблема и какой текст ошибки появился. "
                "Можно прислать скриншот без личных данных.")
    if re.fullmatch(r"(привет|добрый (день|вечер)|здравствуйте|здравствуй|нужна помощь)[\s,!.?]*", text, re.I):
        return "Здравствуйте! Расскажите, пожалуйста, с чем нужна помощь."
    return "Здравствуйте! Спасибо за обращение. Уточню детали и вернусь к вам с ответом."


def _short(text, limit):
    clean = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\u202a-\u202e\u2066-\u2069]", "", text)
    return clean[:limit] + ("…" if len(clean) > limit else "")


def _get(link, ticket):
    with database() as c:
        return c.execute("""SELECT * FROM support_chats
            WHERE conn=? AND ticket=? AND stamp>? AND state='open'""",
            (link["conn"], ticket, int(time.time()) - DAY)).fetchone()


def _forget(c, conn, peer):
    c.execute("""UPDATE support_chats SET state='closed',draft='',excerpt='',title='',ticket=?
                 WHERE conn=? AND peer=?""", (_token(), conn, peer))


def _send(link, row, automatic=False, rule=None):
    """Claim the exact incoming revision before sending. Never retry an ambiguous send."""
    from . import telegram_bot as tg
    conn, peer = link["conn"], row["peer"]
    if not link["enabled"] or not link["reply"] or link["mode"] == "off":
        return "Нет разрешения на ответ. Проверь подключение через /support."
    now = int(time.time())
    if now - row["stamp"] >= DAY:
        return "Окно ответа истекло. Дождись нового сообщения."
    with database() as c:
        c.execute("BEGIN IMMEDIATE")
        current = c.execute("""SELECT 1 FROM support_links WHERE conn=? AND revision=?
            AND enabled=1 AND reply=1 AND mode!='off'""", (conn, link["revision"])).fetchone()
        if not current:
            return "Подключение изменилось. Открой /support."
        if rule:
            hit = c.execute("SELECT stamp FROM support_hits WHERE conn=? AND peer=? AND rule=?",
                            (conn, peer, rule["rule"])).fetchone()
            if hit and hit["stamp"] > now - DAY:
                return "Этот ответ уже отправлялся за сутки. Проверь диалог."
            claimed = c.execute("""UPDATE support_chats SET state='sending'
                                   WHERE conn=? AND ticket=? AND state='open' AND manual=0""",
                                (conn, row["ticket"]))
            if claimed.rowcount:
                c.execute("INSERT OR REPLACE INTO support_hits VALUES(?,?,?,?)", (conn, peer, rule["rule"], now))
        elif automatic:
            claimed = c.execute("""UPDATE support_chats SET last_auto=?
                WHERE conn=? AND ticket=? AND state='open' AND manual=0 AND last_auto<?""",
                (now, conn, row["ticket"], now - DAY))
        else:
            claimed = c.execute("""UPDATE support_chats SET state='sending',manual=1
                WHERE conn=? AND ticket=? AND state='open'""", (conn, row["ticket"]))
        if claimed.rowcount != 1:
            return "Карточка устарела. Открой /support."
    try:
        tg._call("sendMessage", business_connection_id=conn, chat_id=peer,
                 text=rule["answer"] if rule else ACK if automatic else row["draft"],
                 link_preview_options={"is_disabled": True},
                 reply_parameters={"message_id": row["mid"], "allow_sending_without_reply": False})
    except Exception:
        if not automatic or rule:
            with database() as c:
                c.execute("""UPDATE support_chats SET state='open',ticket=?,manual=1
                          WHERE conn=? AND ticket=? AND state='sending'""",
                          (row["ticket"] if rule else _token(), conn, row["ticket"]))
        return "Доставку подтвердить не удалось. Проверь диалог перед повтором и открой /support."
    if not automatic or rule:
        with database() as c:
            _forget(c, conn, peer)
    return ""



def _normalize(question):
    return " ".join(question.casefold().replace("ё", "е").split()).rstrip(" .!?")


def _receive(link, msg, edited):
    chat, author = msg.get("chat") or {}, msg.get("from") or {}
    peer, mid = chat.get("id"), msg.get("message_id")
    uid, conn = link["uid"], link["conn"]
    if (chat.get("type") != "private" or type(peer) is not int or peer <= 0
            or type(mid) is not int or mid <= 0 or link["mode"] == "off"
            or msg.get("sender_business_bot") or author.get("is_bot") or str(peer) == uid):
        return
    now = int(time.time())
    stamp = msg.get("date", 0)
    if not now - DAY < stamp <= now + 30:
        return
    outgoing = str(author.get("id")) == uid
    if not outgoing and author.get("id") != peer:
        return
    text = (msg.get("text") or msg.get("caption") or "").strip()
    media = any(k in msg for k in ("photo", "voice", "video", "video_note", "document", "audio"))
    if not outgoing and not (text or media):
        return
    title = _short("@" + author["username"] if author.get("username") else
                   author.get("first_name") or "Клиент", 60)
    ticket = _token()
    with database() as c:
        c.execute("BEGIN IMMEDIATE")
        old = c.execute("SELECT * FROM support_chats WHERE conn=? AND peer=?", (conn, peer)).fetchone()
        if old and (mid < old["mid"] or (mid == old["mid"] and not edited)):
            return
        if edited and (not old or mid != old["mid"] or old["state"] != "open"):
            return
        recent = old and old["stamp"] > now - DAY
        manual = bool(outgoing or (recent and old["manual"]))
        last = old["last_auto"] if recent else 0
        rule = None
        if outgoing:
            title, excerpt, draft = "", "", ""
        else:
            excerpt = _short(text or "Вложение • посмотри в исходном чате", 600)
            if text and not media and not msg.get("forward_origin"):
                rule = c.execute("""SELECT * FROM support_rules WHERE uid=? AND workspace=? AND question=?""",
                                 (uid, link["workspace"], _normalize(text))).fetchone()
            draft = rule["answer"] if rule else _reply_draft(text, media)
        c.execute("""INSERT OR REPLACE INTO support_chats
                     (conn,peer,mid,stamp,ticket,title,excerpt,draft,state,last_auto,manual)
                     VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                  (conn, peer, mid, stamp, ticket, title, excerpt, draft,
                   "closed" if outgoing else "open", last, manual))
    if outgoing:
        return
    note = "Сообщение изменено" if edited else ""
    if (link["reply"] and not edited and not manual and 0 <= now - stamp < 300
            and ((link["mode"] == "ack" and last < now - DAY) or (link["mode"] == "faq" and rule))):
        row = _get(link, ticket)
        if row:
            if link["mode"] == "faq":
                note = _send(link, row, True, rule)
                if not note:
                    return _screen(uid, None, "<b>✓ Ответ по базе  •  " + escape(title) + "</b>\n\n"
                                   + escape(excerpt) + "\n\n" + escape(rule["answer"]),
                                   [[_button("Поддержка", "menu")]])
            else:
                note = _send(link, row, True) or "Получение подтверждено"
    _card(link, ticket, None, note)


def handle(update):
    if "business_connection" in update:
        return _connection(update["business_connection"])
    kind = next(k for k in UPDATES[1:] if k in update)
    msg = update[kind]
    conn = msg.get("business_connection_id")
    if not conn:
        return
    if kind == "deleted_business_messages":
        peer = msg["chat"]["id"]
        with database() as c:
            row = c.execute("SELECT mid FROM support_chats WHERE conn=? AND peer=?", (conn, peer)).fetchone()
            if row and row["mid"] in msg["message_ids"]:
                _forget(c, conn, peer)
        return
    link = _resolve(conn)
    if link:
        _receive(link, msg, kind == "edited_business_message")


def menu(uid, mid=None, page=0):
    from . import telegram_bot as tg
    link = _link(uid)
    lines = ["<b>Поддержка · Soul</b>", ""]
    rows = []
    if not link or not link["enabled"]:
        name = escape(db.get_state("tg_me") or "AI_helppbot")
        lines.extend(["Аккаунт пока не подключён.", "",
                      "Открой настройки Telegram → Telegram для бизнеса → Чат-боты "
                      "и выбери <b>@" + name + "</b>.",
                      "Оставь только клиентские чаты и разреши отвечать на сообщения. "
                      "Затем вернись сюда с того же аккаунта."])
        if db.get_state("support_capable") != "1":
            lines.append("\nЕсли бот не находится, включи режим секретаря в @BotFather.")
    else:
        mode = {"ack":"Подтверждать получение", "draft":"Черновики", "off":"Пауза",
                "faq":"Ответы по базе"}[link["mode"]]
        lines.append("Режим  •  <b>" + mode + "</b>")
        if not link["reply"]:
            lines.append("В Telegram не выдано право отвечать клиентам.")
        if link["mode"] == "ack":
            lines.extend(["\nПервое входящее за сутки получит ответ", "<i>" + escape(ACK) + "</i>",
                          "Остальные ответы отправляешь ты."])
        elif link["mode"] == "faq":
            lines.append("Отвечаю при точном совпадении с вопросом из базы. Остальное ждет твоего ответа.")
        elif link["mode"] == "draft":
            lines.append("Клиент получит ответ только после нажатия «Отправить».")
        else:
            lines.append("Новые обращения не обрабатываются.")
        if link["mode"] != "off":
            with database() as c:
                tickets = c.execute("""SELECT ticket,title FROM support_chats
                             WHERE conn=? AND stamp>? AND state='open' ORDER BY stamp DESC""",
                             (link["conn"], int(time.time()) - DAY)).fetchall()
            lines.append(f"\nЖдут ответа  •  <b>{len(tickets)}</b>")
            page = min(page, max(0, (len(tickets)-1)//5))
            for r in tickets[page*5:page*5+5]:
                rows.append([_button(r["title"], "view:"+r["ticket"])])
            nav = []
            if page:
                nav.append(_button("‹ Назад", f"page:{page-1}"))
            if len(tickets) > (page+1)*5:
                nav.append(_button("Дальше ›", f"page:{page+1}"))
            if nav:
                rows.append(nav)
        rev = link["revision"]
        rows.append([_button("База ответов", "rules")])
        if link["mode"] != "draft":
            rows.append([_button("Только черновики", "draft:"+rev)])
        if link["reply"] and link["mode"] == "draft":
            rows.append([_button("Настроить автоответ", "preview:"+rev)])
        if link["mode"] != "off":
            rows.append([_button("Пауза", "off:"+rev)])
    lines.extend(["", "<i>Для ответа храню ID чата, фрагмент последнего обращения и черновик "
                  "до 24 часов. Файлы не скачиваю. Карточки остаются в твоём чате с ботом.</i>"])
    if uid == tg.owner():
        extra = db.get_state("support_operator:" + uid)
        if extra:
            rows.append([_button("Отключить отдельный аккаунт", "unlink:"+extra)])
        else:
            rows.append([_button("Подключить другой аккаунт", "invite")])
    rows.append([_button("Обновить", "menu")] + ([tg.main_button()] if tg.workspace(uid) else []))
    _screen(uid, mid, "\n".join(lines), rows)


def _card(link, ticket, mid=None, note=""):
    row = _get(link, ticket)
    uid = link["uid"]
    if not row:
        return menu(uid, mid)
    lines = ["<b>Поддержка  •  " + escape(row["title"]) + "</b>"]
    if note:
        lines.append("<i>" + escape(note) + "</i>")
    lines.extend(["", escape(row["excerpt"]), "", "<b>Черновик</b>", escape(row["draft"])])
    rows = []
    if link["reply"]:
        rows.append([_button("Отправить", "send:"+ticket), _button("Изменить", "edit:"+ticket)])
    else:
        lines.append("\nРазреши ответы в настройках Telegram для бизнеса.")
    rows.append([_button("Закрыть без ответа", "close:"+ticket), _button("Поддержка", "menu")])
    _screen(uid, mid, "\n".join(lines), rows)


def click(uid, value, mid):
    global _invite
    from . import telegram_bot as tg
    action, _, key = value.partition(":")
    if uid == tg.owner():
        operator = db.get_state("support_operator:" + uid)
        if action == "invite" and not operator:
            code = secrets.token_urlsafe(20)
            _invite = (uid, time.monotonic()+600, code)
            return _screen(uid, None, "<b>Отдельный аккаунт поддержки</b>\n\n"
                           "Скопируй ссылку и открой её с аккаунта Soul support. Нажми «Запустить». "
                           "Ссылка одноразовая и действует 10 минут. Не передавай её другим людям.\n\n"
                           "<code>https://t.me/AI_helppbot?start=support_"+code+"</code>\n\n"
                           "<i>Аккаунт сможет управлять только своими обращениями.</i>",
                           [[_button("Отменить ссылку", "revoke")]])
        if action == "revoke":
            _invite = None
            return menu(uid, mid)
        if operator and key == operator:
            if action == "unlink":
                return _screen(uid, mid, "Отключить поддержку на отдельном аккаунте и очистить его очередь?",
                               [[_button("Отключить", "remove:"+key), _button("Назад", "menu")]])
            if action == "remove":
                with database() as c:
                    c.execute("DELETE FROM support_chats WHERE conn IN (SELECT conn FROM support_links WHERE uid=?)",
                              (operator,))
                    c.execute("DELETE FROM support_links WHERE uid=?", (operator,))
                    c.execute("DELETE FROM support_rules WHERE uid=? AND workspace=?", (operator,uid))
                    c.execute("DELETE FROM state WHERE key=?", ("support_operator:" + uid,))
                return menu(uid, mid)
    if action == "page" and key.isdecimal():
        return menu(uid, mid, int(key))
    link = _link(uid)
    if not link or not link["enabled"] or action == "menu":
        return menu(uid, mid)
    if action in ("rules", "newrule", "showrule", "delrule"):
        return _rules(link, mid, action, key)
    if action in ("draft", "off", "ack", "preview", "faq"):
        if key != link["revision"] or (action in ("ack", "preview", "faq") and not link["reply"]):
            return menu(uid, mid)
        if action == "preview":
            return _screen(uid, mid, "<b>Автоответ</b>\n\n"+escape(ACK)+
                           "\n\n<i>Не чаще раза в сутки для каждого чата. "
                           "После твоего ответа автоматика в этом диалоге замолчит.</i>",
                           [[_button("Включить", "ack:"+key), _button("Назад", "menu")]])
        with database() as c:
            c.execute("UPDATE support_links SET mode=?,revision=? WHERE uid=? AND revision=?",
                      (action, _token(), uid, key))
            if action == "off":
                c.execute("DELETE FROM support_chats WHERE conn=?", (link["conn"],))
        return menu(uid, mid)
    row = _get(link, key)
    if not row or link["mode"] == "off":
        return _screen(uid, mid, "Карточка устарела. Проверь последнее сообщение.",
                       [[_button("Открыть обращения", "menu")]])
    if action == "view":
        return _card(link, key, mid)
    if action == "edit":
        result = tg._call("sendMessage", chat_id=uid, text="Напиши новый ответ для "+row["title"]+
                          ". Сначала покажу черновик.", protect_content=True,
                          reply_markup={"force_reply":True, "input_field_placeholder":"Текст ответа"})
        _prompts[uid] = (result["message_id"], key)
        return
    if action == "send":
        text = _send(link, row) or "✓ Ответ отправлен · "+escape(row["title"])
    elif action == "close":
        with database() as c:
            _forget(c, link["conn"], row["peer"])
        text = "Обращение закрыто без ответа."
    else:
        return
    _screen(uid, mid, text, [[_button("Все обращения", "menu")]])


def edit_reply(uid, msg):
    """Do not capture unrelated CRM messages or turn a customer draft into a command."""
    from . import telegram_bot as tg
    origin = msg.get("reply_to_message") or {}
    if not origin.get("text", "").startswith(("Напиши новый ответ для ", "Новый шаблон поддержки")):
        return False
    prompt = _prompts.get(uid)
    if not prompt or prompt[0] != origin.get("message_id"):
        tg.send("Открой /support и выбери «Изменить» ещё раз.", uid)
        return True
    content = (msg.get("text") or "").strip()
    link = _link(uid)
    if link and prompt[1] == "newrule":
        _prompts.pop(uid, None)
        _create_rule(link, content)
        return True
    if not link or not _get(link, prompt[1]):
        menu(uid)
        return True
    if not 1 <= len(content) <= 1000:
        tg.send("Нужен текст до 1000 символов. Ответь на запрос ещё раз.", uid)
        return True
    _prompts.pop(uid, None)
    ticket = _token()
    with database() as c:
        c.execute("UPDATE support_chats SET draft=?,ticket=? WHERE conn=? AND ticket=?",
                  (content, ticket, link["conn"], prompt[1]))
    _card(link, ticket)
    return True



def _rules(link, mid, action, key):
    from . import telegram_bot as tg
    uid = link["uid"]
    area = (uid, link["workspace"])
    if action == "newrule":
        result = tg._call("sendMessage", chat_id=uid, protect_content=True,
                          text="Новый шаблон поддержки\n\nПервая строка — вопрос. Со второй строки — ответ. "
                               "Не включай личные данные.\n\nПример\nКак связаться с поддержкой?\n"
                               "Опишите ваш вопрос в этом чате.",
                          reply_markup={"force_reply":True, "input_field_placeholder":"Вопрос и ответ"})
        _prompts[uid] = (result["message_id"], "newrule")
        return
    with database() as c:
        if action == "delrule":
            c.execute("DELETE FROM support_rules WHERE uid=? AND workspace=? AND rule=?", (*area, key))
        rules = c.execute("SELECT * FROM support_rules WHERE uid=? AND workspace=? ORDER BY question", area).fetchall()
        if not rules and link["mode"] == "faq":
            c.execute("UPDATE support_links SET mode='draft',revision=? WHERE uid=?", (_token(), uid))
    for rule in rules:
        if action == "showrule" and key == rule["rule"]:
            return _screen(uid, mid, "<b>"+escape(rule["question"])+"</b>\n\n"+escape(rule["answer"]),
                           [[_button("Удалить", "delrule:"+key), _button("Назад", "rules")]])
    rows = [[_button(_short(r["question"], 42), "showrule:"+r["rule"])] for r in rules]
    if len(rules) < 20:
        rows.append([_button("＋ Новый шаблон", "newrule")])
    if rules and link["reply"] and link["mode"] == "draft":
        rows.append([_button("Включить ответы по базе", "faq:"+link["revision"])])
    rows.append([_button("‹ Поддержка", "menu")])
    _screen(uid, mid, "<b>База ответов</b>\n\nОдин шаблон — один точный вопрос. Регистр и знаки "
            "в конце не важны. В режиме «Ответы по базе» отправлю совпавший ответ не чаще раза "
            "в сутки в каждом чате. Остальные вопросы передам тебе.\n\n"
            "<i>Шаблоны сохраняются до удаления. Добавление шаблона переключает автоответы на черновики.</i>",
            rows)


def _create_rule(link, content):
    uid = link["uid"]
    first, _, rest = content.partition("\n")
    question, answer = _normalize(first), rest.strip()
    if not (3 <= len(question) <= 120 and 1 <= len(answer) <= 1000):
        return _screen(uid, None, "В первой строке нужен вопрос от 3 до 120 символов, "
                       "затем ответ до 1000 символов.", [[_button("Повторить", "newrule")]])
    area = (uid, link["workspace"])
    with database() as c:
        c.execute("BEGIN IMMEDIATE")
        count = c.execute("SELECT COUNT(*) FROM support_rules WHERE uid=? AND workspace=?", area).fetchone()[0]
        if count < 20:
            c.execute("INSERT OR REPLACE INTO support_rules VALUES(?,?,?,?,?)", (*area, _token(), question, answer))
            c.execute("""UPDATE support_links SET mode=CASE WHEN mode='off' THEN 'off' ELSE 'draft' END,
                         revision=? WHERE uid=?""", (_token(),uid))
    _rules(_link(uid), None, "rules", "")

