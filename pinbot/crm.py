"""Private Telegram CRM. No customer chats, profile lookups or outbound outreach."""
import datetime as dt
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager, closing
from zoneinfo import ZoneInfo

from . import db, telegram_bot as tg

ZONE = ZoneInfo("Europe/Moscow")
STAGES = ("Написал", "Переговоры", "Сотрудничество", "Отказ")
DOTS = ("🔵", "🟠", "🟢", "⚪")
ACTIONS = ("Написать ещё раз", "Проконтролировать", "Проконсультировать")
MENU = "👥 CRM"
REPORT = "📋 Сводка"
PAGE = 6
forms = {}

SCHEMA = """
CREATE TABLE IF NOT EXISTS crm_contacts(
    id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL,
    tg TEXT COLLATE NOCASE NOT NULL, ig TEXT COLLATE NOCASE NOT NULL,
    stage INTEGER NOT NULL CHECK(stage BETWEEN 0 AND 3),
    created INTEGER NOT NULL, rev INTEGER NOT NULL DEFAULT 1,
    due INTEGER, task INTEGER, notified INTEGER DEFAULT 0, lease INTEGER DEFAULT 0,
    UNIQUE(owner,tg), UNIQUE(owner,ig));
CREATE INDEX IF NOT EXISTS crm_todo ON crm_contacts(owner,due);
CREATE TABLE IF NOT EXISTS crm_daily(
    owner TEXT PRIMARY KEY, sent TEXT NOT NULL, lease INTEGER DEFAULT 0);
"""


def now():
    return dt.datetime.now(ZONE)


@contextmanager
def database():
    with closing(db.conn()) as c:
        c.executescript(SCHEMA)
        with c:
            yield c


def stamp(day, hour=10, minute=0):
    return int(dt.datetime.combine(day, dt.time(hour,minute), ZONE).timestamp())


def pretty(ts):
    return dt.datetime.fromtimestamp(ts, ZONE).strftime("%d.%m в %H:%M")


def defaults(stage):
    if stage in (0, 2):
        return stamp(now().date()+dt.timedelta(days=1 if stage == 0 else 2)), int(stage == 2)
    return None, None


def parse_handle(raw, network, bare=False):
    domain = r"(?:www\.)?(?:t\.me|telegram\.me)" if network == "tg" else r"(?:www\.|m\.)?instagram\.com"
    m = re.fullmatch(rf"(?:https?://)?{domain}/@?([^/?#\s]+)/?(?:[?#]\S*)?",raw.strip(),re.I)
    if m:
        name = m[1]
    elif raw.startswith("@") or bare:
        name = raw.removeprefix("@")
    else:
        return None
    if network == "tg":
        if re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{2,31}",name) and name.lower() not in (
                "joinchat","addstickers","proxy","share","login","addlist","iv","boost","invoice"):
            return name
    elif (re.fullmatch(r"[a-zA-Z0-9_.]{1,30}",name) and not name.startswith(".")
          and not name.endswith(".") and ".." not in name
          and name.lower() not in ("p","reel","reels","stories","explore","direct","accounts","share","tv")):
        return name
    return None


def pair(text):
    parts = text.split()
    if len(parts) != 2:
        return None
    for a,b in (parts,parts[::-1]):
        name = parse_handle(a,"tg",True)
        ig = parse_handle(b,"ig")
        if name and ig:
            return name,ig


def custom_time(text):
    m = re.fullmatch(r"(\d{1,2})\.(\d{1,2})(?:\.(\d{4}))?\s+(\d{1,2}):(\d{2})",text)
    if m:
        day,month,year,hour,minute = m.groups()
        today = now()
        y = int(year or today.year)
        if not year and (int(month),int(day)) < (today.month,today.day):
            y += 1
        try:
            t = dt.datetime(y,int(month),int(day),int(hour),int(minute),tzinfo=ZONE)
            if t > today:
                return int(t.timestamp())
        except ValueError:
            pass


def key(row):
    return f"{row['id']}:{row['rev']}"


def button(label, data):
    return {"text":label, "callback_data":"crm:"+data}


def grid(choices):
    return [choices[i:i+2] for i in range(0,len(choices),2)]


def stages(prefix):
    return grid([button(f"{DOTS[n]} {label}", f"{prefix}:{n}") for n,label in enumerate(STAGES)])


def back():
    return [button("‹ Партнёры","home"),button("📋 Сводка","summary")]


def send(chat, text, rows, mid=None):
    if not tg.workspace(chat):
        return False
    args = dict(chat_id=chat,text=text,parse_mode="HTML",disable_web_page_preview=True,
                reply_markup={"inline_keyboard":rows})
    if mid:
        try:
            tg._call("editMessageText",message_id=mid,**args)
            return True
        except RuntimeError as exc:
            if "message is not modified" in str(exc):
                return True
            # A very old message may no longer be editable.
    tg._call("sendMessage",**args)
    return True


def clear(chat):
    forms.pop(chat,None)
    if tg._waiting.get(chat) == "crm":
        tg._waiting.pop(chat,None)


def wait(chat, mode, **values):
    forms[chat] = dict(mode=mode,expires=time.monotonic()+1800,**values)
    tg._waiting[chat] = "crm"


def select(chat, cid):
    with database() as c:
        return c.execute("SELECT * FROM crm_contacts WHERE owner=? AND id=?", (tg.workspace(chat),cid)).fetchone()


def counts(c, chat):
    tally = dict(c.execute("SELECT stage,count(*) FROM crm_contacts WHERE owner=? GROUP BY stage",(tg.workspace(chat),)))
    return [tally.get(i,0) for i in range(4)]


def home(chat, mid=None):
    clear(chat)
    with database() as c:
        nums = counts(c,chat)
    total = sum(nums)
    navigation = [button("Задачи","list:tasks:0")]
    if total:
        navigation.insert(0, button("Все контакты","list:all:0"))
    rows = [[button("＋ Новый контакт","new"),button("Найти","search")], navigation]
    footer = [tg.main_button()]
    if tg.dashboard_url().startswith("https://"):
        footer.insert(0,tg.mini_button("Миниапп", "partners"))
    rows.append(footer)
    lines = [f"<b>Партнёры · {total}</b>", ""]
    if total:
        bot = bot_name()
        for i, count in enumerate(nums):
            title = STAGES[i]
            if count:
                title = shortcut(bot, f"list_{i}", title)
            lines.append(f"{DOTS[i]}  {title}  •  <b>{count}</b>")
        lines += ["","<i>Нажми на статус, чтобы открыть список.</i>"]
    else:
        lines += ["Добавь первого партнёра одним сообщением", "<code>@username instagram.com/profile</code>",
                  "", "<i>После первого контакта сводка будет приходить в 10:00 мск.</i>"]
    return send(chat, "\n".join(lines), rows, mid)


def bot_name():
    name = db.get_state("tg_me") or ""
    return name if re.fullmatch(r"[a-zA-Z0-9_]{3,32}",name) else ""


def shortcut(bot, target, label):
    if not bot:
        return f"{label} /{target}"
    return f'<a href="https://t.me/{bot}?start={target}">{label}</a>'


def handle_link(chat, text):
    # Only read-only destinations. Each lookup still uses the sender's workspace.
    match = re.fullmatch(r"(?:/start |/)(?:card_([1-9][0-9]{0,15})|list_([0-3]))",text)
    if not match or not tg.workspace(chat):
        return False
    clear(chat)
    tg._pending.pop(chat,None)
    tg._waiting.pop(chat,None)
    if match[1]:
        hit = select(chat,int(match[1]))
        if hit:
            card(chat,hit)
        else:
            send(chat,"<b>Карточка недоступна</b>\nОбнови список партнёров.",[back()])
    else:
        listing(chat,match[2],0)
    return True


def links(r):
    return (f'<a href="https://t.me/{r["tg"]}">@{r["tg"]}</a>  ·  '
            f'<a href="https://www.instagram.com/{r["ig"]}/">instagram.com/{r["ig"]}</a>')


def card(chat,r,mid=None,notice=""):
    if not r:
        return home(chat,mid)
    k = key(r)
    i = r["stage"]
    text = (notice+"\n\n" if notice else "") + (
        f'<b><a href="https://t.me/{r["tg"]}">@{r["tg"]}</a></b> • <i>{STAGES[i].lower()}</i>\n'
        f'<a href="https://www.instagram.com/{r["ig"]}/">instagram.com/{r["ig"]}</a>')
    rows = [[button("Изменить статус","status:"+k),button("⏰ Напомнить","task:"+k)]]
    if r["due"]:
        text += f'\n\n<b>{ACTIONS[r["task"]]}</b>\n<i>{pretty(r["due"])} мск</i>'
        rows.append([button("✓ Готово","done:"+k),button("На завтра","later:"+k)])
    rows += [[button("✎ Исправить","edit:"+k),button("＋ Новый","new")],back()]
    return send(chat,text,rows,mid)


def line(r, bot):
    name = f'<a href="https://t.me/{r["tg"]}">@{r["tg"]}</a>'
    stage = shortcut(bot, f'card_{r["id"]}', STAGES[r["stage"]].lower())
    instagram = f'<a href="https://www.instagram.com/{r["ig"]}/">Instagram</a>'
    return f"{name} • <i>{stage}</i> • {instagram}"


def hint(bot):
    return "<i>Ник открывает чат, статус — карточку.</i>" if bot else "<i>Команда рядом со статусом открывает карточку.</i>"


def task_line(r, bot, when):
    return f'{line(r,bot)}\n<b>{ACTIONS[r["task"]]}</b> • <i>{when}</i>'


def listing(chat, mode, page, mid=None):
    params = [tg.workspace(chat)]
    cond, order, label = "", "id DESC", "Все контакты"
    if mode == "tasks":
        cond, order, label = " AND due IS NOT NULL", "due,id", "Задачи"
    elif mode in ("0","1","2","3"):
        cond, label = " AND stage=?",STAGES[int(mode)]
        params.append(int(mode))
    elif mode != "all":
        return home(chat,mid)
    with database() as c:
        expr = " FROM crm_contacts WHERE owner=?"+cond
        total = c.execute("SELECT count(*)"+expr,params).fetchone()[0]
        pages = max(1,(total+PAGE-1)//PAGE)
        page = min(page,pages-1)
        contacts = c.execute("SELECT *"+expr+" ORDER BY "+order+" LIMIT ? OFFSET ?", (*params,PAGE,page*PAGE)).fetchall()
    text = [f"<b>{label} · {total}</b>"]
    rows = []
    bot = bot_name()
    if not contacts:
        text.append("<i>Нет запланированных задач.</i>" if mode=="tasks" else "<i>Здесь пока нет контактов.</i>")
    elif mode=="tasks":
        today = now().date()
        previous = None
        for r in contacts:
            date = dt.datetime.fromtimestamp(r["due"],ZONE)
            caption = "Просрочено" if date.date()<today else "Сегодня" if date.date()==today else "Дальше"
            if caption!=previous:
                text.append(f"<b>{caption}</b>")
                previous = caption
            when = date.strftime("%H:%M" if caption=="Сегодня" else "%d.%m в %H:%M")
            text.append(task_line(r,bot,when))
        text.append(hint(bot))
    else:
        text.extend(["\n".join(line(r,bot) for r in contacts),hint(bot)])
    if pages>1:
        text.append(f"<i>Страница {page+1} из {pages}</i>")
        rows.append([button(caption,f"list:{mode}:{n}") for caption,n in [("‹ Назад",page-1),("Далее ›",page+1)] if 0<=n<pages])
    rows.append([button("‹ Партнёры","home"),button("＋ Новый","new")])
    return send(chat,"\n\n".join(text),rows,mid)


def summary(chat, current=None, automatic=False, mid=None, full=False):
    current = current or now()
    day = current.date()
    start, end = stamp(day,0), stamp(day+dt.timedelta(days=1),0)
    with database() as c:
        nums = counts(c,chat)
        new = c.execute("SELECT count(*) FROM crm_contacts WHERE owner=? AND created>=? AND created<?",
                        (tg.workspace(chat),start,end)).fetchone()[0]
        jobs = c.execute("""SELECT * FROM crm_contacts WHERE owner=? AND due<?
                            ORDER BY due,id""",(tg.workspace(chat),end)).fetchall()
    lines = [f"<b>📋 Сводка  ·  {day:%d.%m.%Y}</b>", f"<i>На {current:%H:%M} мск</i>",""]
    rows = []
    bot = bot_name()
    full=full or automatic
    if full:
        from . import briefing
        lines += briefing.sections(chat,current)
        lines.append("<b>Партнёры</b>")
    visible=2 if full else 4
    for caption, subset in [("🔴 Просрочено",[r for r in jobs if r["due"]<start]),
                             ("🗓 Сегодня",[r for r in jobs if r["due"]>=start])]:
        if not subset:
            continue
        lines.append(f"<b>{caption} · {len(subset)}</b>")
        for r in subset[:visible]:
            when = pretty(r["due"]) if r["due"] < start else dt.datetime.fromtimestamp(r["due"],ZONE).strftime("%H:%M")
            lines.append("\n"+task_line(r,bot,when))
        if len(subset)>visible:
            lines.append(f"<i>Ещё {len(subset)-visible} в разделе «Задачи»</i>")
        lines.append("")
    if not jobs:
        lines += ["Задач по партнёрам на сегодня нет." if full else "<b>На сегодня всё сделано</b>",""]
    added = f"  <i>+{new} сегодня</i>" if new else ""
    lines.append(f"<b>Контакты · {sum(nums)}</b>"+added)
    lines += [f"{DOTS[i]} {stage}  <b>{nums[i]}</b>" for i,stage in enumerate(STAGES)]
    if jobs:
        lines += ["", hint(bot)]
    rows.append([button("Все задачи","list:tasks:0"),button("‹ Партнёры","home")])
    if full:
        rows += [[{"text":"Второй мозг","callback_data":"mem:home"},{"text":"Конкуренты","callback_data":"radar:home"}],
                 [{"text":"Напоминания","callback_data":"voice:list"},tg.main_button()]]
        if len("\n".join(lines))>3950:
            lines=[s for s in lines if "start=card_" not in s]
            lines.append(f"Задачи партнёров · {len(jobs)}. Открой «Все задачи».")
    if not send(chat,"\n".join(lines),rows,mid):
        return
    if automatic:
        with database() as c:
            c.execute("UPDATE crm_daily SET sent=?,lease=0 WHERE owner=?",(day.isoformat(),chat))
            # The morning message is the reminder for the default 10:00 tasks.
            c.executemany("UPDATE crm_contacts SET notified=1 WHERE owner=? AND id=? AND rev=?",
                          [(chat,r["id"],r["rev"]) for r in jobs if r["due"]<=stamp(day)])


def _deliver():
    """Run every minute even while Pinterest is paused. Retry failed sends after five minutes."""
    chat = tg.owner()
    if not chat or not tg.token():
        return
    current = now()
    ts = int(current.timestamp())
    day = current.date()
    with database() as c:
        initial=day if current.hour>=12 else day-dt.timedelta(days=1)
        c.execute("INSERT OR IGNORE INTO crm_daily(owner,sent) VALUES(?,?)",(chat,initial.isoformat()))
        daily = c.execute("""UPDATE crm_daily SET lease=? WHERE owner=? AND sent<? AND lease<=?
                            AND ? >= ?""",(ts+300,chat,day.isoformat(),ts,ts,stamp(day))).rowcount
    if daily:
        summary(chat,current,True)
    with database() as c:
        due = c.execute("""SELECT * FROM crm_contacts WHERE owner=? AND due<=? AND notified=0
                         AND lease<=? AND NOT (due=? AND EXISTS(
                         SELECT 1 FROM crm_daily WHERE owner=? AND sent<?))
                         ORDER BY due,id LIMIT 5""",(chat,ts,ts,stamp(day),chat,day.isoformat())).fetchall()
    for r in due:
        with database() as c:
            if not c.execute("""UPDATE crm_contacts SET lease=? WHERE owner=? AND id=? AND rev=?
                             AND notified=0 AND lease<=?""",(ts+300,chat,r["id"],r["rev"],ts)).rowcount:
                continue
        if send(chat, f'<b>⏰ {ACTIONS[r["task"]]}</b>\n{links(r)}\n<i>{pretty(r["due"])} мск</i>',
                [[button("Открыть карточку",f'open:{r["id"]}')],
                 [button("✓ Готово","done:"+key(r)),button("На завтра","later:"+key(r))]]):
            with database() as c:
                c.execute("UPDATE crm_contacts SET notified=1,lease=0 WHERE id=? AND rev=? AND owner=?",
                          (r["id"],r["rev"],chat))
        if len(due)>1:
            time.sleep(1.1)


def conflicts(chat, name, ig, exclude=0):
    with database() as c:
        return c.execute("SELECT * FROM crm_contacts WHERE owner=? AND id!=? AND (tg=? OR ig=?)",
                         (tg.workspace(chat),exclude,name,ig)).fetchall()


def duplicates(chat, matches):
    clear(chat)
    bot = bot_name()
    text = ["<b>Контакт уже есть</b>", "Совпадает Telegram или Instagram. Данные не изменены.", ""]
    text.extend(line(r,bot) for r in matches)
    return send(chat,"\n".join(text+["",hint(bot)]),[back()])


def draft(chat,name,ig):
    matches = conflicts(chat,name,ig)
    if matches:
        return duplicates(chat,matches)
    nonce = secrets.token_hex(5)
    wait(chat,"confirm",name=name,ig=ig,nonce=nonce)
    return send(chat,f"<b>3 из 3 · Статус</b>\n@{name}\ninstagram.com/{ig}\n\n<i>Выбери статус для сохранения</i>",
                stages("save:"+nonce)+[[button("Отмена","home")]])


def insert(c, chat, name, ig, stage):
    due,task = defaults(stage)
    cur = now()
    cid = c.execute("""INSERT INTO crm_contacts(owner,tg,ig,stage,created,due,task)
                     VALUES(?,?,?,?,?,?,?)""",(chat,name,ig,stage,
                                             int(cur.timestamp()),due,task)).lastrowid
    # No catch-up digest when joining after 10 am.
    sent = cur.date() if cur.hour>=10 else cur.date()-dt.timedelta(days=1)
    c.execute("INSERT OR IGNORE INTO crm_daily(owner,sent) VALUES(?,?)",(chat,sent.isoformat()))
    return cid


def save(chat,form,stage,mid):
    try:
        with database() as c:
            cid = insert(c,tg.workspace(chat),form["name"],form["ig"],stage)
    except sqlite3.IntegrityError:
        return duplicates(chat,conflicts(chat,form["name"],form["ig"]))
    clear(chat)
    return card(chat,select(chat,cid),mid,"<b>✓ Сохранено</b>")


def update(chat, r, mid=None, **changes):
    if not set(changes) <= {"tg","ig","stage","due","task"}:
        raise ValueError
    fields = ",".join(k+"=?" for k in changes)
    if "due" in changes:
        fields += ",notified=0,lease=0"
    try:
        with database() as c:
            ok = c.execute(f"UPDATE crm_contacts SET {fields},rev=rev+1 WHERE owner=? AND id=? AND rev=?",
                           (*changes.values(),tg.workspace(chat),r["id"],r["rev"])).rowcount
    except sqlite3.IntegrityError:
        return duplicates(chat,conflicts(chat,changes.get("tg",r["tg"]),changes.get("ig",r["ig"]),r["id"]))
    clear(chat)
    return card(chat,select(chat,r["id"]),mid,"" if ok else "<i>Карточка уже изменилась.</i>")


def ask(chat,mode,prompt,mid=None,**kwargs):
    wait(chat,mode,**kwargs)
    return send(chat,prompt,[[button("Отмена","home")]],mid)


def by_username(chat, name):
    with database() as c:
        return c.execute("SELECT * FROM crm_contacts WHERE owner=? AND tg=?",
                         (tg.workspace(chat), name)).fetchone()


def start_partner(chat, name):
    existing = by_username(chat, name)
    if existing:
        clear(chat)
        return card(chat, existing, notice="<b>Контакт уже есть</b>")
    return ask(chat, "ig", f"<b>2 из 3 · Instagram</b>\nTelegram • @{name}\n\n"
               "Пришли ссылку на профиль Instagram или ник без @.\n"
               "<i>Новый @ник начнёт другую карточку.</i>", name=name)


def quick(chat, text):
    """Intercept explicit Telegram profiles, not arbitrary form input or commands."""
    name = parse_handle(text, "tg")
    parsed = pair(text) if not name else None
    if parsed and tg._waiting.get(chat) == "videos" and "instagram.com/" not in text.lower():
        # Keep bulk channel edits such as @first @second distinct from TG + Instagram.
        return False
    if not name and not parsed:
        return False
    clear(chat)
    tg._waiting.pop(chat, None)
    tg._pending.pop(chat, None)
    if parsed:
        draft(chat, *parsed)
    else:
        start_partner(chat, name)
    return True


def answer(chat,text):
    form = forms.get(chat)
    if not form or form["expires"] < time.monotonic():
        return home(chat)
    mode = form["mode"]
    if mode=="shortcut":
        return command(chat,form["cmd"],text)
    if mode in ("new","ig","confirm") and (parsed:=pair(text)):
        return draft(chat,*parsed)
    if mode=="new":
        if name:=parse_handle(text,"tg",True):
            return start_partner(chat, name)
        return send(chat,"Пришли @username или ссылку t.me/username.",[back()])
    if mode=="ig":
        if ig:=parse_handle(text,"ig",True):
            return draft(chat,form["name"],ig)
        return send(chat,"Нужна ссылка на профиль Instagram, например instagram.com/profile.",[back()])
    if mode=="confirm":
        return send(chat,"Нажми статус в карточке выше или начни заново.",[back()])
    if mode=="search":
        query = (parse_handle(text,"ig") or parse_handle(text,"tg") or text.lstrip("@")).lower()
        if not re.fullmatch(r"[a-z0-9._]{1,32}",query):
            return send(chat,"Введи часть ника или ссылку на профиль.",[back()])
        with database() as c:
            found = c.execute("""SELECT * FROM crm_contacts WHERE owner=? AND
                               (instr(lower(tg),?) OR instr(lower(ig),?)) ORDER BY id DESC LIMIT 11""",
                              (tg.workspace(chat),query,query)).fetchall()
        if len(found)==1:
            clear(chat)
            return card(chat,found[0])
        title = "Совпадений нет" if not found else "Найдено · "+("10+" if len(found)>10 else str(len(found)))
        bot = bot_name()
        lines = [f"<b>{title}</b>",""]
        if found:
            lines += [line(r,bot) for r in found[:10]] + ["",hint(bot)]
        lines.append("<i>Можно уточнить ник.</i>")
        return send(chat,"\n".join(lines),[back()])
    r = select(chat,form["id"])
    if not r or r["rev"]!=form["rev"]:
        clear(chat)
        return card(chat,r,notice="<i>Карточка изменилась. Выбери действие ещё раз.</i>")
    if mode=="date":
        if ts:=custom_time(text):
            return update(chat,r,due=ts,task=form["task"])
        return send(chat,"Укажи будущую дату и время по Москве в формате <code>ДД.ММ.ГГГГ ЧЧ:ММ</code>.",[back()])
    if mode in ("tg","instagram"):
        field = "tg" if mode=="tg" else "ig"
        if value:=parse_handle(text,field,True):
            return update(chat,r,**{field:value})
        return send(chat,"Не распознал профиль. Проверь ник или ссылку.",[back()])


def click(chat,data,mid):
    # The Telegram entry point checks sender and private chat before this handler.
    parts = data.split(":")
    action = parts[0]
    form = forms.get(chat)
    if action=="save":
        if (len(parts)!=3 or not form or form["mode"]!="confirm" or form["expires"]<time.monotonic()
                or form["nonce"]!=parts[1] or parts[2] not in ("0","1","2","3")):
            return send(chat,"Эта форма уже закрыта. Открой /crm.",[back()])
        return save(chat,form,int(parts[2]),mid)
    clear(chat)
    tg._pending.pop(chat,None)
    tg._waiting.pop(chat,None)
    if action=="summary":
        return summary(chat,mid=mid)
    if action=="home":
        return home(chat,mid)
    if action=="new":
        return ask(chat,"new","<b>1 из 3 · Telegram</b>\nПришли @username или ссылку t.me.\n\n"
                   "<i>Быстрый ввод двух полей</i>\n<code>@username instagram.com/profile</code>",mid)
    if action=="search":
        return ask(chat,"search","<b>Поиск</b>\nПришли часть ника без @ или ссылку на Instagram.",mid)
    if action=="list" and len(parts)==3 and re.fullmatch(r"\d{1,8}",parts[2]):
        return listing(chat,parts[1],int(parts[2]),mid)
    if len(parts)<2 or any(not re.fullmatch(r"[0-9]{1,16}",v) for v in parts[1:]):
        return home(chat,mid)
    cid = int(parts[1])
    r = select(chat,cid)
    if not r:
        return home(chat,mid)
    k = key(r)
    if action=="open":
        # Keep the original digest or contact list available for the next action.
        return card(chat,r,None)
    if action=="back":
        return card(chat,r,mid)
    if len(parts)<3 or int(parts[2])!=r["rev"]:
        return card(chat,r,mid,"<i>Данные обновились. Выбери действие ещё раз.</i>")
    cancel = [button("‹ К карточке",f"back:{cid}")]
    if action=="status":
        return send(chat,links(r)+"\n\n<b>Выбери статус</b>\n<i>При смене статуса заменю прежнее напоминание.</i>",
                    stages("set:"+k)+[cancel],mid)
    if action=="set" and len(parts)==4 and parts[3] in ("0","1","2","3"):
        stage = int(parts[3])
        if stage==r["stage"]:
            return card(chat,r,mid)
        due,task = defaults(stage)
        return update(chat,r,mid,stage=stage,due=due,task=task)
    if action=="done":
        return update(chat,r,mid,due=None,task=None)
    if action=="later" and r["due"]:
        return update(chat,r,mid,due=stamp(now().date()+dt.timedelta(days=1)))
    if action=="task":
        return send(chat,links(r)+"\n\n<b>Что сделать?</b>",
                    [[button(name,f"when:{k}:{i}")] for i,name in enumerate(ACTIONS)]+[cancel],mid)
    if action in ("when","due") and len(parts)>=4 and parts[3] in ("0","1","2"):
        task = int(parts[3])
        if action=="when":
            return send(chat,f"<b>{ACTIONS[task]}</b> · @{r['tg']}\n<i>Когда напомнить? Время московское.</i>",
                        grid([button(label,f"due:{k}:{task}:{i}") for i,label in enumerate(
                            ("Через час","Завтра в 10:00","Через 2 дня","Своя дата"))])+[cancel],mid)
        if len(parts)==5 and parts[4] in ("0","1","2","3"):
            n = int(parts[4])
            if n==3:
                example = (now()+dt.timedelta(days=1)).strftime("%d.%m %H:%M")
                return ask(chat,"date",f"<b>Дата и время · мск</b>\nНапример, <code>{example}</code>",
                           mid,id=cid,rev=r["rev"],task=task)
            due = stamp(now().date()+dt.timedelta(days=n)) if n else int(now().timestamp())+3600
            return update(chat,r,mid,due=due,task=task)
    if action=="edit":
        return send(chat,links(r)+"\n\n<b>Что исправить?</b>",
                    [[button("Telegram","tg:"+k),button("Instagram","instagram:"+k)],
                     [button("Удалить контакт","remove:"+k)],cancel],mid)
    if action in ("tg","instagram"):
        prompt = ("Пришли новый ник Telegram без @." if action=="tg" else
                  "Пришли ссылку на профиль Instagram или ник без @.")
        return ask(chat,action,prompt+"\n<i>Отдельный @ник начнёт добавление партнёра.</i>",
                   mid,id=cid,rev=r["rev"])
    if action=="remove":
        return send(chat,links(r)+"\n\n<b>Удалить контакт и задачу?</b>",
                    [[button("Да, удалить","delete:"+k)],cancel],mid)
    if action=="delete":
        with database() as c:
            c.execute("DELETE FROM crm_contacts WHERE id=? AND owner=? AND rev=?",(cid,tg.workspace(chat),r["rev"]))
        return home(chat,mid)
    return card(chat,r,mid)


STATUS_COMMANDS = ("wrote","talk","deal","reject")
COMMANDS = {
    "crm":"Контакты и статусы", "new":"Добавить · @ник и ссылка Instagram",
    "summary":"Сводка и дела на сегодня", "tasks":"Все напоминания",
    "find":"Найти по нику Telegram или Instagram", "remind":"Назначить задачу · @ник",
    "wrote":"Написал · @ник", "talk":"Переговоры · @ник",
    "deal":"Сотрудничество · @ник", "reject":"Отказ · @ник",
}


def command(chat, cmd, arg):
    if cmd=="crm":
        return home(chat)
    if cmd=="summary":
        return summary(chat)
    if cmd=="tasks":
        return listing(chat,"tasks",0)
    if cmd=="new":
        if not arg:
            return click(chat,"new",None)
        if parsed:=pair(arg):
            return save(chat,{"name":parsed[0],"ig":parsed[1]},0,None)
        wait(chat,"new")
        return answer(chat,arg)
    if cmd=="find":
        if not arg:
            return click(chat,"search",None)
        wait(chat,"search")
        return answer(chat,arg)
    if cmd not in (*STATUS_COMMANDS,"remind"):
        return home(chat)
    if not arg:
        title = "Выбрать напоминание" if cmd=="remind" else STAGES[STATUS_COMMANDS.index(cmd)]
        return ask(chat,"shortcut",f"<b>{title}</b>\nПришли ник без @ или команду целиком\n"
                   f"<code>/{cmd} @username</code>",cmd=cmd)
    name = parse_handle(arg,"tg",True)
    r = by_username(chat, name)
    if not r:
        return ask(chat,"shortcut","<b>Контакт не найден</b>\nПроверь ник Telegram или добавь через /new.",cmd=cmd)
    clear(chat)
    if cmd=="remind":
        return click(chat,"task:"+key(r),None)
    stage = STATUS_COMMANDS.index(cmd)
    if r["stage"]==stage and stage!=0:
        return card(chat,r)
    due,task = defaults(stage)
    return update(chat,r,stage=stage,due=due,task=task)


def tick():
    # Keep transport errors (including API URLs) out of scheduler logs.
    try:
        _deliver()
        if db.get_state("crm_error"):
            db.set_state("crm_error","")
    except Exception as exc:
        db.set_state("crm_error",type(exc).__name__)
