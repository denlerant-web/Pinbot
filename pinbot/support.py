"""Private Telegram Business inbox. An operator only sees their own connected chats."""
from contextlib import closing, contextmanager
from html import escape
import math
import re
import secrets
import time

from . import db, renewal

UPDATES = ("business_connection", "business_message", "edited_business_message",
           "deleted_business_messages")
DAY = 86400
DELAY = 300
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
            if "deadline" not in {r[1] for r in c.execute("PRAGMA table_info(support_chats)")}:
                c.execute("BEGIN IMMEDIATE")
                if "deadline" not in {r[1] for r in c.execute("PRAGMA table_info(support_chats)")}:
                    c.execute("ALTER TABLE support_chats ADD COLUMN deadline REAL NOT NULL DEFAULT 0")
                c.commit()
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
    # One approved rollout for the existing Jarvis connection. Never opt in
    # a new connection, a paused account or a second workspace on restart.
    owner = tg.owner()
    if not owner or db.get_state("tg_shared_workspace") != owner:
        return
    with database() as c:
        c.execute("BEGIN IMMEDIATE")
        once = c.execute("INSERT OR IGNORE INTO state VALUES(?,?)",
                         ("soul_renewal_rollout_v1", "done"))
        if not once.rowcount:
            return
        links = c.execute("SELECT * FROM support_links WHERE enabled=1 AND workspace=?", (owner,)).fetchall()
        if (ready and len(links) == 1 and links[0]["reply"] and links[0]["mode"] != "off"
                and scope(links[0]["uid"]) == owner):
            _mode(c, links[0], "renewal")


def _mode(c, link, mode):
    if not c.execute("UPDATE support_links SET mode=?,revision=? WHERE uid=? AND revision=?",
                     (mode, _token(), link["uid"], link["revision"])).rowcount:
        return
    c.execute("UPDATE support_chats SET deadline=0 WHERE conn=?", (link["conn"],))
    if mode == "renewal":
        c.execute("INSERT OR REPLACE INTO state VALUES(?,?)",
                  ("renewal_start:" + link["uid"], str(int(time.time()))))
    if mode == "off":
        c.execute("DELETE FROM support_chats WHERE conn=?", (link["conn"],))


def diagnostics():
    from . import telegram_bot as tg
    with database() as c:
        active = c.execute("""SELECT uid,workspace FROM support_links WHERE workspace=?
                            AND enabled=1 AND mode='renewal' AND reply=1""", (tg.owner(),)).fetchall()
        row = c.execute("SELECT COUNT(*),SUM(reply),SUM(mode='renewal' AND reply=1) FROM support_links WHERE workspace=? AND enabled=1",
                        (tg.owner(),)).fetchone()
    return dict(ready=db.get_state("support_capable") == "1", connected=row[0],
                reply_enabled=row[1] or 0, renewal_enabled=row[2] or 0, delay_seconds=DELAY,
                photo_ready=bool(active) and all(_photo(item) for item in active),
                error=db.get_state("support_error") or None)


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
        if same and not reply:
            c.execute("UPDATE support_chats SET deadline=0 WHERE conn=?", (old["conn"],))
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
    c.execute("""UPDATE support_chats SET state='closed',deadline=0,draft='',excerpt='',title='',ticket=?
                 WHERE conn=? AND peer=?""", (_token(), conn, peer))


def _recent_hit(c, uid, peer, now):
    return c.execute("""SELECT 1 FROM support_hits WHERE conn=? AND peer=?
                        AND rule='renewal' AND stamp>?""", ("uid:"+uid, peer, now-DAY)).fetchone()


PHOTO_HELP = ("Пришли в личный чат Джарвиса один скриншот как фото с подписью /support_photo. "
              "Можно также ответить этой командой на своё фото в чате с ботом.")


def _photo_key(workspace, uid):
    return "renewal_photo:" + workspace + ":" + uid


def _photo(link):
    # The owner supplies the workspace default. A support account can change only its own image.
    workspace = link["workspace"]
    return (db.get_state(_photo_key(workspace, link["uid"])) or
            db.get_state(_photo_key(workspace, workspace)))


def photo_command(uid, msg):
    """Only explicit uploads in a verified operator's private chat may supply a Telegram file_id."""
    from . import telegram_bot as tg
    if (msg.get("caption") or msg.get("text") or "").strip() != "/support_photo":
        return False
    if str((msg.get("from") or {}).get("id")) != uid or msg.get("business_connection_id"):
        return True
    workspace = scope(uid)
    link = _link(uid)
    if not workspace or (uid != tg.owner() and not (link and link["enabled"])):
        tg.send("Добавить фото может владелец или подключённый аккаунт поддержки.", uid)
        return True
    source = msg if msg.get("photo") else (msg.get("reply_to_message") or {})
    sizes = source.get("photo") or []
    if (not sizes or source.get("media_group_id") or source.get("has_protected_content")
            or str((source.get("from") or {}).get("id")) != uid
            or str((source.get("chat") or {}).get("id")) != uid):
        tg.send(PHOTO_HELP, uid)
        return True
    best = max(sizes, key=lambda x: x.get("width", 0) * x.get("height", 0))
    photo = best.get("file_id")
    if not photo or best.get("file_size", 0) > 10_000_000:
        tg.send("Нужно одно фото до 10 МБ. " + PHOTO_HELP, uid)
        return True
    # Verify Telegram can reuse the photo before replacing a working template.
    try:
        tg._call("sendPhoto", chat_id=uid, photo=photo, caption=renewal.BILLING,
                 reply_markup=_renewal_button(), protect_content=True)
    except Exception:
        tg.send("Не удалось проверить фото. Настройки не изменены. " + PHOTO_HELP, uid)
        return True
    db.set_state(_photo_key(workspace, uid), photo)
    tg.send("✓ Фото сохранено. Выше пример ответа. К обеим инструкциям прикреплю этот снимок.", uid)
    return True


def _renewal_button():
    return {"inline_keyboard":[[{"text":renewal.BUTTON, "url":renewal.URL}]]}


def _send(link, row, automatic=False):
    """Claim the exact incoming revision. No automatic retry on an uncertain delivery."""
    from . import telegram_bot as tg
    conn, peer = link["conn"], row["peer"]
    if not link["enabled"] or not link["reply"] or link["mode"] == "off":
        return "Нет разрешения на ответ. Проверь подключение через /support."
    now = time.time()
    if now - row["stamp"] >= DAY:
        return "Окно ответа истекло. Дождись нового сообщения."
    text = renewal.match(row["excerpt"]) if automatic else row["draft"]
    if automatic and (link["mode"] != "renewal" or not text):
        return "Нужен ответ оператора."
    if text in (renewal.STANDARD, renewal.BILLING):
        photo = _photo(link)
        if not photo:
            return "Инструкцию не отправил. Нет фото. " + PHOTO_HELP
        method = "sendPhoto"
        payload = dict(photo=photo, caption=text, reply_markup=_renewal_button())
    else:
        method = "sendMessage"
        payload = dict(text=text, link_preview_options={"is_disabled":True})
    with database() as c:
        c.execute("BEGIN IMMEDIATE")
        current = c.execute("""SELECT 1 FROM support_links WHERE conn=? AND revision=?
            AND enabled=1 AND reply=1 AND mode!='off'""", (conn, link["revision"])).fetchone()
        if not current:
            return "Подключение изменилось. Открой /support."
        if automatic:
            if _recent_hit(c, link["uid"], peer, now):
                return "Ответ уже отправлялся за сутки."
            claimed = c.execute("""UPDATE support_chats SET state='sending',deadline=0,last_auto=?
                WHERE conn=? AND ticket=? AND state='open' AND manual=0 AND last_auto<=?
                AND deadline>0 AND deadline<=? AND deadline>?""",
                (now, conn, row["ticket"], now-DAY, now, now-DELAY))
            if claimed.rowcount:
                c.execute("INSERT OR REPLACE INTO support_hits VALUES(?,?,'renewal',?)",
                          ("uid:"+link["uid"], peer, now))
        else:
            claimed = c.execute("""UPDATE support_chats SET state='sending',manual=1,deadline=0
                WHERE conn=? AND ticket=? AND state='open'""", (conn, row["ticket"]))
        if claimed.rowcount != 1:
            return "Карточка устарела. Открой /support."
    try:
        tg._call(method, business_connection_id=conn, chat_id=peer, **payload,
                 reply_parameters={"message_id":row["mid"], "allow_sending_without_reply":False})
    except Exception:
        with database() as c:
            c.execute("""UPDATE support_chats SET state='open',ticket=?,manual=1
                      WHERE conn=? AND ticket=? AND state='sending'""",
                      (row["ticket"] if automatic else _token(), conn, row["ticket"]))
        return "Доставку подтвердить не удалось. Проверь диалог перед повтором и открой /support."
    with database() as c:
        _forget(c, conn, peer)
    return ""


def poll_timeout():
    with database() as c:
        due = c.execute("SELECT MIN(deadline) FROM support_chats WHERE deadline>0").fetchone()[0]
    return 50 if due is None else min(50, max(0, math.ceil(due-time.time())))


def dispatch_due():
    """Only after getUpdates returns empty. Re-poll before each additional send."""
    now = time.time()
    with database() as c:
        row = c.execute("""SELECT * FROM support_chats WHERE deadline>0 AND deadline<=?
                           ORDER BY deadline LIMIT 1""", (now,)).fetchone()
        if not row:
            return
        link = c.execute("SELECT * FROM support_links WHERE conn=?", (row["conn"],)).fetchone()
    valid = (link and link["enabled"] and link["reply"] and link["mode"] == "renewal"
             and scope(link["uid"]) == link["workspace"])
    if renewal.greeting(row["excerpt"]):
        with database() as c:
            c.execute("""UPDATE support_chats SET state='closed',deadline=0,title='',excerpt='',draft=''
                         WHERE ticket=?""", (row["ticket"],))
        return
    note = "Нужен твой ответ"
    if valid and now-row["deadline"] < DELAY and renewal.match(row["excerpt"]):
        note = _send(link, row, automatic=True)
        if not note:
            return
    with database() as c:
        c.execute("UPDATE support_chats SET deadline=0,manual=1 WHERE ticket=?", (row["ticket"],))
    if valid and _get(link, row["ticket"]):
        _card(link, row["ticket"], note=note)


def _normalize(question):
    return " ".join(question.casefold().replace("ё", "е").split()).rstrip(" .!?")


def _receive(link, msg, edited):
    chat, author = msg.get("chat") or {}, msg.get("from") or {}
    peer, mid = chat.get("id"), msg.get("message_id")
    uid, conn = link["uid"], link["conn"]
    if (chat.get("type") != "private" or type(peer) is not int or peer <= 0
            or type(mid) is not int or mid <= 0 or link["mode"] == "off" or str(peer) == uid):
        return
    now = time.time()
    stamp = msg.get("date", 0)
    outgoing = str(author.get("id")) == uid or bool(msg.get("sender_business_bot"))
    if (not outgoing and (author.get("id") != peer or author.get("is_bot"))) or not now-DAY < stamp <= now+30:
        return
    text = (msg.get("text") or msg.get("caption") or "").strip()
    media = not msg.get("text") or any(k in msg for k in (
        "photo", "voice", "video", "video_note", "document", "audio", "sticker", "contact",
        "poll", "animation", "forward_origin", "via_bot", "quote", "external_reply"))
    title = _short("@" + author["username"] if author.get("username") else
                   author.get("first_name") or "Клиент", 60)
    ticket = _token()
    active = link["mode"] == "renewal" and link["reply"]
    start = int(db.get_state("renewal_start:" + uid) or 0)
    deadline = 0
    with database() as c:
        c.execute("BEGIN IMMEDIATE")
        old = c.execute("SELECT * FROM support_chats WHERE conn=? AND peer=?", (conn, peer)).fetchone()
        pending = old and old["deadline"] > 0
        if edited and pending and mid < old["mid"]:
            # An earlier part of the batch changed. Never act on the former text.
            _forget(c, conn, peer)
            c.execute("UPDATE support_chats SET manual=1 WHERE conn=? AND peer=?", (conn, peer))
            c.commit()
            return _changed_notice(uid, title)
        if old and (mid < old["mid"] or (mid == old["mid"] and not edited)):
            return
        if edited and (not old or mid != old["mid"] or old["state"] != "open"):
            return
        if outgoing and not old and msg.get("sender_business_bot"):
            return
        recent = old and old["stamp"] > now-DAY
        manual = bool(outgoing or (recent and old["manual"]))
        last = old["last_auto"] if recent else 0
        if outgoing:
            title, excerpt, draft = "", "", ""
        else:
            combined = (old["excerpt"] + "\n" if pending and not edited else "") + text
            excerpt = _short(combined or "Вложение • посмотри в исходном чате", 600)
            rule = None
            if text and not media:
                rule = c.execute("""SELECT * FROM support_rules WHERE uid=? AND workspace=? AND question=?""",
                                 (uid, link["workspace"], _normalize(text))).fetchone()
            draft = rule["answer"] if rule else _reply_draft(text, media)
            if active:
                blocked = (manual or edited or media or not text or len(combined)>350 or excerpt != combined
                           or renewal.handoff(combined) or not 0 <= now-stamp < DELAY or stamp < start
                           or (recent and not pending and old["state"] == "open"))
                if blocked:
                    manual = True
                elif last <= now-DAY and not _recent_hit(c, uid, peer, now):
                    deadline = now + DELAY
                    draft = renewal.match(excerpt) or draft
        c.execute("""INSERT OR REPLACE INTO support_chats
                     (conn,peer,mid,stamp,ticket,title,excerpt,draft,state,last_auto,manual,deadline)
                     VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                  (conn, peer, mid, stamp, ticket, title, excerpt, draft,
                   "closed" if outgoing else "open", last, manual, deadline))
    if not outgoing and not deadline:
        note = "Сообщение изменено" if edited else "Нужен твой ответ" if active else ""
        _card(link, ticket, None, note)


def _changed_notice(uid, title):
    _screen(uid, None, "<b>Поддержка  •  " + escape(title) + "</b>\n\n"
            "Переписка изменилась. Автоответ отменён. Проверь чат в Telegram.",
            [[_button("Поддержка", "menu")]])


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
            row = c.execute("SELECT * FROM support_chats WHERE conn=? AND peer=?", (conn, peer)).fetchone()
            if row and (row["mid"] in msg["message_ids"] or row["deadline"]):
                _forget(c, conn, peer)
                if row["deadline"]:
                    c.execute("UPDATE support_chats SET manual=1 WHERE conn=? AND peer=?", (conn, peer))
        if row and row["deadline"] and row["mid"] not in msg["message_ids"]:
            link = _resolve(conn)
            if link:
                _changed_notice(link["uid"], row["title"])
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
        mode = {"renewal":"Автоответ через 5 минут", "off":"Пауза"}.get(link["mode"], "Черновики")
        lines.append("Режим  •  <b>" + mode + "</b>")
        if not link["reply"]:
            lines.append("В Telegram не выдано право отвечать клиентам.")
        if link["mode"] == "renewal":
            if _photo(link):
                lines.append("Фото инструкции  •  <b>прикреплено</b>")
            else:
                lines.append("<b>Жду фото для автоответов.</b> " + PHOTO_HELP)
            lines.extend(["", "Только отмена подписки, автопродление и простые вопросы о списании.",
                          "Жду 5 минут с последнего сообщения. Если ты ответишь, отменю отправку.",
                          "<i>Один автоответ за 24 часа на диалог. Возвраты и спорные вопросы оставлю тебе.</i>"])
        elif link["mode"] == "off":
            lines.append("Новые обращения не обрабатываются.")
        else:
            lines.append("Клиент получит ответ только после нажатия «Отправить».")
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
    lines.extend(["", "<i>Для ответа храню ID чата, текст обращения до 600 символов и черновик "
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
    if row["deadline"]:
        lines.append("<i>Идёт ожидание. «Изменить» или «Закрыть без ответа» отменит автоответ.</i>")
    if note:
        lines.append("<i>" + escape(note) + "</i>")
    lines.extend(["", escape(row["excerpt"]), "", "<b>Черновик</b>", escape(row["draft"])])
    if row["draft"] in (renewal.STANDARD, renewal.BILLING):
        lines.append("📷 Фото инструкции" if _photo(link) else "⚠️ Для отправки нужно фото.")
        lines.append('<a href="' + renewal.URL + '">' + renewal.BUTTON + '</a>')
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
    if action in ("draft", "off", "preview", "renewal"):
        if key != link["revision"] or (action in ("preview", "renewal") and not link["reply"]):
            return menu(uid, mid)
        if action == "preview":
            return _screen(uid, mid, "<b>Автоответ через 5 минут</b>\n\n"+escape(renewal.BILLING)+
                           '\n\n<a href="' + renewal.URL + '">' + renewal.BUTTON + '</a>' +
                           "\n\n<i>При отмене без вопроса о списании отправлю только инструкцию. "
                           "Сложные вопросы передам тебе. Не чаще раза за 24 часа в каждом чате.</i>",
                           [[_button("Включить", "renewal:"+key), _button("Назад", "menu")]])
        with database() as c:
            _mode(c, link, action)
        return menu(uid, mid)
    row = _get(link, key)
    if not row or link["mode"] == "off":
        return _screen(uid, mid, "Карточка устарела. Проверь последнее сообщение.",
                       [[_button("Открыть обращения", "menu")]])
    if action == "view":
        return _card(link, key, mid)
    if action == "edit":
        with database() as c:
            c.execute("UPDATE support_chats SET manual=1,deadline=0 WHERE ticket=?", (key,))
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
    for rule in rules:
        if action == "showrule" and key == rule["rule"]:
            return _screen(uid, mid, "<b>"+escape(rule["question"])+"</b>\n\n"+escape(rule["answer"]),
                           [[_button("Удалить", "delrule:"+key), _button("Назад", "rules")]])
    rows = [[_button(_short(r["question"], 42), "showrule:"+r["rule"])] for r in rules]
    if len(rules) < 20:
        rows.append([_button("＋ Новый шаблон", "newrule")])
    rows.append([_button("‹ Поддержка", "menu")])
    _screen(uid, mid, "<b>База ответов</b>\n\nПри точном совпадении вопроса подставлю ответ "
            "в черновик. Регистр и знаки в конце не важны.\n\n"
            "<i>Шаблоны сохраняются до удаления. Автоматически их не отправляю.</i>", rows)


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
    _rules(_link(uid), None, "rules", "")

