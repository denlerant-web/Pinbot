"""Per-account Telegram notebook. Never fetch submitted links or run forwarded commands."""
from contextlib import closing,contextmanager
import hashlib
from html import escape
import re
import time
from datetime import datetime
from . import crm,db

CATEGORIES={"idea":"💡 Идеи","video":"🎬 Видео","link":"🔗 Ссылки","prompt":"✦ Промпты",
            "photo":"🖼 Изображения","file":"📎 Файлы","audio":"🎙 Аудио","note":"📝 Заметки"}
MEDIA={"video":"sendVideo","animation":"sendAnimation","photo":"sendPhoto","voice":"sendVoice",
       "audio":"sendAudio","document":"sendDocument","video_note":"sendVideoNote"}
SAVE=re.compile(r"^(?:запомни|сохрани|идея|заметка)(?:\s*[:—,]\s*|\s+)(.+)$",re.I|re.S)
URL=re.compile(r"https?://[^\s<>]+",re.I)
SECRET=re.compile(r"(?i)(?:api[_ -]?key|admin_secret|bot_token|пароль|password)\s*[:=]|(?:sk-|AIza|AQ\.)[\w-]{25,}|\b\d{7,12}:[\w-]{30,}")
BATCH=5


@contextmanager
def database():
    with closing(db.conn()) as c,c:
        c.execute("""CREATE TABLE IF NOT EXISTS notebook(
           id INTEGER PRIMARY KEY AUTOINCREMENT, workspace TEXT NOT NULL, chat TEXT NOT NULL,
           category TEXT, body TEXT, media TEXT, file_id TEXT, fingerprint TEXT,
           searchable TEXT, created INTEGER, UNIQUE(workspace,chat,fingerprint))""")
        c.execute("CREATE INDEX IF NOT EXISTS notebook_list ON notebook(workspace,chat,id)")
        yield c


def scope(chat):
    from . import telegram_bot as tg
    return (tg.workspace(chat),str(chat))


def normalized(s):
    return " ".join(s.casefold().replace("ё","е").split())


def excerpt(s,n=55):
    line=" ".join(s.split())
    return line if len(line)<=n else line[:n-1]+"…"


def classify(body,media,info):
    if media in ("video","animation","video_note") or info.get("mime_type","").startswith("video/"):return "video"
    if media=="photo" or info.get("mime_type","").startswith("image/"):return "photo"
    if media in ("voice","audio"):return "audio"
    if media:return "file"
    if re.search(r"\b(?:промпт\w*|prompt|seedance|kling|happywan|image1)\b",body,re.I):return "prompt"
    if re.match(r"(?:идея|идеи|снять|придумал|хочу сделать)\b",body,re.I):return "idea"
    if URL.search(body):return "link"
    return "note"


def save(chat,msg):
    owner,uid=scope(chat)
    if not owner or msg.get("business_connection_id") or msg.get("sender_business_bot"):
        return None,False
    body=(msg.get("text") or msg.get("caption") or "").strip()
    media=next((m for m in MEDIA if msg.get(m)),"")
    info=msg.get(media,{})
    if media=="photo": info=info[-1]
    file_id=info.get("file_id","")
    if not (body or file_id) or SECRET.search(body) or len(body)>4096:
        return None,False
    category=classify(body,media,info)
    ident=info.get("file_unique_id") or file_id
    fingerprint=hashlib.sha256((ident+"\n"+body).encode()).hexdigest()
    label=info.get("file_name") or CATEGORIES[category]
    if not body and info.get("duration"):label+=f" · {int(info['duration'])} с"
    body=body or label
    searchable=normalized(body+" "+label+" "+CATEGORIES[category])
    with database() as c:
        added=c.execute("""INSERT OR IGNORE INTO notebook
                 (workspace,chat,category,body,media,file_id,fingerprint,searchable,created)
                 VALUES(?,?,?,?,?,?,?,?,?)""",
                 (owner,uid,category,body,media,file_id,fingerprint,searchable,int(time.time()))).rowcount
        row=c.execute("SELECT id FROM notebook WHERE workspace=? AND chat=? AND fingerprint=?",
                      (owner,uid,fingerprint)).fetchone()
        return row[0],bool(added)


def button(text,action):
    return {"text":text,"callback_data":"mem:"+action}


def home(chat,mid=None):
    from . import telegram_bot as tg
    with database() as c:
        counts=dict(c.execute("SELECT category,count(*) FROM notebook WHERE workspace=? AND chat=? GROUP BY category",scope(chat)))
    lines=[f"<b>Второй мозг · {sum(counts.values())}</b>","",
           "Перешли сообщение, ссылку или ролик. Для новой мысли напиши <i>«Идея: …»</i> или <i>«Запомни …»</i>.",
           "","<i>Здесь только твои записи. Вложения хранятся в Telegram.</i>"]
    rows=[[button("＋ Записать","save"),button("Найти","search")],[button("Все записи","list:all:0")]]
    choices=[button(f"{title} · {counts[k]}","list:"+k+":0") for k,title in CATEGORIES.items() if counts.get(k)]
    rows.extend(choices[i:i+2] for i in range(0,len(choices),2))
    crm.send(chat,"\n".join(lines),rows+[[tg.main_button()]],mid)


def listing(chat,category="all",page=0,mid=None,query=""):
    from . import telegram_bot as tg
    params=list(scope(chat))
    where="workspace=? AND chat=?"
    if category in CATEGORIES:
        where+=" AND category=?"
        params.append(category)
    if query:
        for word in normalized(query).split()[:8]:
            where+=" AND instr(searchable,?)>0"
            params.append(word)
    with database() as c:
        total=c.execute("SELECT count(*) FROM notebook WHERE "+where,params).fetchone()[0]
        page=min(page,max(0,(total-1)//BATCH))
        items=c.execute("SELECT * FROM notebook WHERE "+where+" ORDER BY id DESC LIMIT ? OFFSET ?",params+[BATCH,page*BATCH]).fetchall()
    title="Поиск · "+excerpt(query,40) if query else CATEGORIES.get(category,"Все записи")
    lines=[f"<b>{escape(title)} · {total}</b>"]
    rows=[]
    for i,r in enumerate(items,1):
        date=datetime.fromtimestamp(r["created"],crm.ZONE)
        lines+=["",f"<b>{i}.</b>  {escape(excerpt(r['body'],110))}",f"<i>{CATEGORIES[r['category']]}  ·  {date:%d.%m}</i>"]
    if items:rows.append([button(str(i),"open:"+str(r["id"])) for i,r in enumerate(items,1)])
    else:lines+=["","Записей пока нет." if not query else "Ничего не нашёл. Попробуй часть слова."]
    nav=[]
    # Queries stay in this account's private state, never in callback_data.
    if query:
        import secrets
        token=secrets.token_hex(5)
        _queries[chat]=(token,query)
        category="q"+token
    if page:nav.append(button("‹ Назад",f"list:{category}:{page-1}"))
    if (page+1)*BATCH<total:nav.append(button("Дальше ›",f"list:{category}:{page+1}"))
    if nav: rows.append(nav)
    rows+=[[button("‹ Второй мозг","home"),button("Поиск","search")],[tg.main_button()]]
    crm.send(chat,"\n".join(lines),rows,mid)


_queries={}


def card(chat,ident,mid=None,notice="",mode="open"):
    from . import telegram_bot as tg
    key=(*scope(chat),ident)
    with database() as c:
        item=c.execute("SELECT * FROM notebook WHERE workspace=? AND chat=? AND id=?",key).fetchone()
        if item and mode=="delete":
            c.execute("DELETE FROM notebook WHERE workspace=? AND chat=? AND id=?",key)
            item=None
    if not item:
        return crm.send(chat,"Запись удалена." if mode=="delete" else "Запись недоступна.",[[button("‹ Второй мозг","home")]],mid)
    r=dict(item)
    if mode=="send":
        try:
            if r["media"] and r["file_id"]:
                tg._call(MEDIA[r["media"]],chat_id=chat,**{r["media"]:r["file_id"]})
            if len(r["body"])>650:
                tg._call("sendMessage",chat_id=chat,text=r["body"],disable_web_page_preview=True)
        except Exception:
            tg.send("Не получилось открыть вложение. Проверь исходное сообщение.",chat)
        return
    if mode=="confirm":
        return crm.send(chat,"Удалить запись из памяти Джарвиса?\n\n"+escape(excerpt(r["body"],120)),
               [[button("Удалить",f"delete:{ident}"),button("Отмена",f"open:{ident}")]],mid)
    date=datetime.fromtimestamp(r["created"],crm.ZONE)
    title=f"{CATEGORIES[r['category']]}  ·  {date:%d.%m в %H:%M}"
    content=r["body"] if len(r["body"])<=650 else r["body"][:645]+"…"
    text=(notice+"\n\n" if notice else "")+f"<b>{title}</b>\n\n"+escape(content,quote=False)
    rows=[]
    if r["file_id"] or len(r["body"])>650:
        rows.append([button("Открыть полностью",f"send:{ident}")])
    rows+=[[button("‹ Второй мозг","home"),button("Удалить",f"confirm:{ident}")],[tg.main_button()]]
    crm.send(chat,text,rows,mid)


def capture(chat,msg):
    from . import telegram_bot as tg
    ident,added=save(chat,msg)
    if not ident:
        return tg.send("Не сохранил. Пришли текст или вложение без паролей и ключей.",chat)
    return card(chat,ident,notice="✓ Сохранено" if added else "Уже в памяти · дубль не добавлен")


def click(chat,value,mid=None):
    from . import telegram_bot as tg
    if not tg.workspace(chat):return
    tg._waiting.pop(chat,None)
    crm.clear(chat)
    if value=="home":return home(chat,mid)
    if value in ("save","search"):
        tg._waiting[chat]="mem_"+value
        prompt="Пришли текст, ссылку или файл." if value=="save" else "Что найти? Напиши одно или несколько слов."
        return crm.send(chat,prompt,[[button("Отмена","home")]],mid)
    if m:=re.fullmatch(r"list:([a-z0-9]{1,14}):([0-9]{1,7})",value):
        category,page=m.groups()
        query=""
        if category.startswith("q"):
            token,query=_queries.get(chat,("",""))
            if category!="q"+token:return click(chat,"search",mid)
        return listing(chat,category,int(page),mid,query)
    if m:=re.fullmatch(r"(open|send|confirm|delete):([0-9]{1,15})",value):
        return card(chat,int(m[2]),mid,mode=m[1])


def forwarded(msg):
    return any(k in msg for k in ("forward_origin","forward_date","forward_from","forward_from_chat"))


def receive(chat,msg):
    from . import telegram_bot as tg
    text=(msg.get("text") or "").strip()
    mode=tg._waiting.get(chat)
    if forwarded(msg):
        capture(chat,msg)
        return True
    if text.startswith("/"):return False
    if mode in ("mem_save","mem_search"):
        tg._waiting.pop(chat,None)
        if mode=="mem_search":
            if text: listing(chat,query=text[:200])
            else: click(chat,"search")
        else: capture(chat,msg)
        return True
    if match:=SAVE.match(text):
        capture(chat,{"text":text if text.lower().startswith("иде") else match[1]})
        return True
    if not mode and not msg.get("reply_to_message") and URL.fullmatch(text):
        capture(chat,msg)
        return True
    return False

