"""Public product pages and owner-selected public Telegram channels. No user cookies."""
import json
import re
import threading
import time
from contextlib import closing,contextmanager
from html import escape
from datetime import datetime
import httpx
from bs4 import BeautifulSoup
from . import db,crm

SITES={
    "syntx":("SYNTX","https://syntx.ai/","price"),
    "krea":("Krea","https://www.krea.ai/pricing","price"),
    "runway":("Runway","https://runway.com/pricing","price"),
    "pika":("Pika","https://pika.art/pricing","price"),
    "knews":("Krea","https://www.krea.ai/docs/changelog","updates"),
    "rnews":("Runway","https://runway.com/changelog","updates"),
    "gpt":("GPTunneL","https://gptunnel.ru/","features"),
    "@syntxfamily":("SYNTX Family","https://t.me/s/syntxfamily","channel"),
}
CHANNEL=re.compile(r"[a-zA-Z][a-zA-Z0-9_]{3,31}")
LOCK=threading.Lock()
TITLES={"price":"Тарифы","promo":"Акции","news":"Функции","post":"Публикации"}
PRICE=re.compile(r"[$€]\s*\d+(?:[.,]\d+)?(?:[–-][$€]?\d+)?$")
DEAL=re.compile(r"\b(?:save \d+%|\d+%\s*off|[а-я]*скидк[аиу]|промокод)",re.I)
PLANS={"syntx":{"Basic","Pro","Elite","VIP","Ultra Elite"},
       "runway":{"Free","Standard","Pro","Max"},
       "krea":{"Free","Basic","Pro","Max","Business"},
       "pika":{"Starter","Creator","Fancy","Free"}}


@contextmanager
def database():
    with closing(db.conn()) as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS radar_sources(
          id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT, key TEXT, enabled INTEGER DEFAULT 1,
          snapshot TEXT, checked INTEGER, attempted INTEGER, failure TEXT, UNIQUE(owner,key));
        CREATE TABLE IF NOT EXISTS radar_events(
          id INTEGER PRIMARY KEY AUTOINCREMENT, source INTEGER, at INTEGER, label TEXT, detail TEXT, link TEXT);
        CREATE INDEX IF NOT EXISTS radar_recent ON radar_events(at,source);
        """)
        with c:
            yield c


def seed(c,owner):
    c.executemany("INSERT OR IGNORE INTO radar_sources(owner,key) VALUES(?,?)",[(owner,k) for k in SITES])


def source(key):
    if key in SITES:
        return SITES[key]
    if key.startswith("@") and CHANNEL.fullmatch(key[1:]):
        return key,"https://t.me/s/"+key[1:],"channel"
    raise ValueError


def clean(text,n=130):
    return " ".join(text.split())[:n]


def parse(key,html):
    soup=BeautifulSoup(html,"html.parser")
    kind=source(key)[2]
    if kind=="channel":
        posts={}
        for node in soup.select(".tgme_widget_message[data-post]"):
            channel,_,pid=node["data-post"].partition("/")
            if channel.lower()!=key[1:] or not re.fullmatch(r"[0-9]{1,14}",pid):
                continue
            body=node.select_one(".tgme_widget_message_text")
            posts[pid]=clean(body.get_text(" ",strip=True)) if body else "Медиапубликация"
        if not posts:
            raise ValueError
        return {"post":posts}
    words=[clean(x,280) for x in soup.stripped_strings]
    if kind=="price":
        # Compare listed values, not calculated monthly costs. The sites show
        # several billing intervals and discounts on the same page.
        prices=[]
        plans=set()
        last_index=-2
        for i,w in enumerate(words):
            if not PRICE.fullmatch(w):continue
            context=words[max(0,i-20):i]
            plan=next((v for v in reversed(context) if v in PLANS[key]),"")
            if plan:
                # The first tariff cards precede comparison tables and FAQ examples.
                if plan in plans and last_index!=i-1:continue
                if any(v.startswith("Price / mo") for v in context):continue
                plans.add(plan)
            elif plans:continue
            prices.append((plan+" " if plan else "")+w.replace(" ",""))
            last_index=i
        prices=list(dict.fromkeys(prices))
        if len(prices)<2:
            raise ValueError
        deals=sorted({w for w in words if len(w)<=88 and DEAL.search(w) and not re.search(r"\d:\d",w)})
        return {"price":prices[:22],"promo":deals[:10]}
    if key=="rnews":
        items=[words[i+2] for i,w in enumerate(words[:-2]) if re.fullmatch(r"[A-Za-z]{3,9} \d{1,2}, 20\d\d",w)]
    else:
        items=[clean(h.get_text(" ",strip=True)) for h in soup.select("h2" if key=="knews" else "h2,h3")]
        items=[w for w in items if w not in {"Documentation Index","On this page","Product updates","FAQ","Что вы хотите создать?"}]
    items=list(dict.fromkeys(w for w in items if 3<len(w)<=110))
    if len(items)<2:
        raise ValueError
    return {"news":items[:32]}


def diff(key,old,new):
    url=source(key)[1]
    if "post" in new:
        latest=max(map(int,old["post"]))
        for pid,detail in sorted(new["post"].items(),key=lambda x:int(x[0])):
            if int(pid)>latest:
                label="promo" if DEAL.search(detail) else "post"
                yield label,detail,"https://t.me/"+key[1:]+"/"+pid
        return
    for field,items in new.items():
        prev=old.get(field,[])
        added=[x for x in items if x not in prev]
        if field=="news":
            for item in reversed(added[:5]):
                yield field,item,url
        elif set(prev)!=set(items):
            removed=[x for x in prev if x not in items]
            chunks=[]
            if added: chunks.append("появилось " + ", ".join(added[:4]))
            if removed: chunks.append("исчезло " + ", ".join(removed[:4]))
            yield field,clean(" · ".join(chunks),230),url


def fetch(key):
    url=source(key)[1]
    # Only fixed first-party URLs, never a URL from a message or redirect.
    with httpx.stream("GET",url,timeout=12,follow_redirects=False,
                      headers={"Accept-Language":"en-US,en;q=0.8","User-Agent":"Mozilla/5.0 (compatible; SOUL updates/1.0)"}) as res:
        res.raise_for_status()
        data=bytearray()
        for block in res.iter_bytes(65536):
            if len(data)+len(block)>4_000_000:
                raise ValueError
            data.extend(block)
        return parse(key,data.decode("utf8","replace"))


def scan(only=None):
    from . import telegram_bot as tg
    owner=tg.owner()
    if not owner or not LOCK.acquire(False):
        return
    try:
        now=int(time.time())
        with database() as c:
            seed(c,owner)
            rows=c.execute("SELECT * FROM radar_sources WHERE owner=? AND enabled=1",(owner,)).fetchall()
            c.execute("DELETE FROM radar_events WHERE at<?",(now-30*86400,))
        for row in rows:
            if only and row["key"]!=only: continue
            if now-(row["attempted"] or 0)<(21540 if not row["failure"] else 2700): continue
            try:
                new=fetch(row["key"])
                changes=[] if not row["snapshot"] else list(diff(row["key"],json.loads(row["snapshot"]),new))
                with database() as c:
                    if not c.execute("""UPDATE radar_sources SET snapshot=?,checked=?,attempted=?,failure=NULL
                                  WHERE id=? AND enabled=1 AND owner=?""",
                                  (json.dumps(new,ensure_ascii=False),now,now,row["id"],owner)).rowcount:
                        continue
                    c.executemany("INSERT INTO radar_events(source,at,label,detail,link) VALUES(?,?,?,?,?)",
                                  [(row["id"],now,*event) for event in changes])
            except Exception as exc:
                with database() as c:
                    c.execute("UPDATE radar_sources SET attempted=?,failure=? WHERE id=?",
                              (now,type(exc).__name__,row["id"]))
    finally:
        LOCK.release()


def report(owner,since=0,limit=5,offset=0):
    with database() as c:
        seed(c,owner)
        sources=c.execute("SELECT * FROM radar_sources WHERE owner=? ORDER BY id",(owner,)).fetchall()
        events=c.execute("""SELECT e.*,s.key FROM radar_events e JOIN radar_sources s ON s.id=e.source
                 WHERE s.owner=? AND s.enabled=1 AND e.at>=?
                 ORDER BY e.at DESC,e.id DESC LIMIT ? OFFSET ?""",(owner,since,limit,offset)).fetchall()
    return sources,events


def status(owner):
    if not owner: return {}
    rows,_=report(owner,limit=0)
    active=[r for r in rows if r["enabled"]]
    return {"sources":len(active),"checked":sum(bool(r["checked"]) for r in active),
            "failed":[r["key"] for r in active if r["failure"] and r["key"] in SITES],
            "errors":sum(bool(r["failure"]) for r in active),"scanning":LOCK.locked()}


def line(r,n=145):
    name=source(r["key"])[0]
    return f'<a href="{escape(r["link"])}">{escape(name)}</a> · <i>{TITLES[r["label"]]}</i>\n{escape(clean(r["detail"],n))}'


def tariffs(data):
    grouped={}
    for item in data["price"]:
        plan,_,amount=item.rpartition(" ")
        grouped.setdefault(plan,[]).append(amount)
    lines=[(plan+"  ·  " if plan else "")+" / ".join(amounts) for plan,amounts in grouped.items()]
    if data["promo"]:
        example=max(data["promo"],key=len)
        lines.append("На странице · "+example)
    return "\n".join(lines)


def show(chat,action="home",mid=None):
    from . import telegram_bot as tg
    owner=tg.workspace(chat)
    if not owner:return
    def button(name,data):
        return {"text":name,"callback_data":"radar:"+data}
    notice=""
    if action.startswith("add:") and chat==owner:
        name=action[4:].removeprefix("@").lower()
        if not CHANNEL.fullmatch(name):
            notice="Для добавления укажи публичный канал, например /watch @channel."
        else:
            with database() as c:
                count=c.execute("SELECT count(*) FROM radar_sources WHERE owner=? AND key LIKE '@%' AND enabled=1",(owner,)).fetchone()[0]
                if count<15:
                    c.execute("""INSERT INTO radar_sources(owner,key) VALUES(?,?)
                      ON CONFLICT(owner,key) DO UPDATE SET enabled=1,attempted=NULL,snapshot=NULL
                      WHERE enabled=0""",(owner,"@"+name))
                    notice="Канал в списке. Первая проверка создаст точку отсчёта."
                else: notice="Уже подключено 15 каналов."
            if count<15: threading.Thread(target=scan,args=("@"+name,),daemon=True).start()
    if action.startswith("toggle:") and chat==owner:
        with database() as c:
            c.execute("""UPDATE radar_sources SET enabled=1-enabled,snapshot=NULL,checked=NULL,
                   failure=NULL,attempted=NULL WHERE id=? AND owner=?""",(action[7:],owner))
        action="sources"
    page=int(action[5:]) if re.fullmatch("page:[0-9]{1,4}",action) else 0
    sources,events=report(owner,limit=6,offset=page*5)
    active=[r for r in sources if r["enabled"]]
    checked=[r for r in active if r["checked"] and not r["failure"]]
    stamp=max([r["checked"] for r in checked],default=0)
    lines=["<b>Конкуренты · SOUL</b>",f"Проверено страниц и каналов · {len(checked)} из {len(active)}"]
    if stamp: lines.append(datetime.fromtimestamp(stamp,crm.ZONE).strftime("<i>Последняя проверка · %d.%m в %H:%M мск</i>"))
    rows=[]
    if notice:lines.extend(["",notice])
    if action=="today":
        lines+=["","<i>Последние доступные данные. На страницах тарифов могут одновременно отображаться обычные и акционные цены.</i>"]
        for r in active:
            if not r["snapshot"]:continue
            name,url,kind=source(r["key"])
            data=json.loads(r["snapshot"])
            if kind=="price":
                desc=tariffs(data)
            elif kind=="channel":
                pid=max(data["post"],key=int)
                desc=data["post"][pid]
                url="https://t.me/"+r["key"][1:]+"/"+pid
            else:desc=" · ".join(data["news"][:2])
            date=datetime.fromtimestamp(r["checked"],crm.ZONE)
            block=["",f'<a href="{url}">{escape(name)}</a>  ·  <i>{date:%d.%m %H:%M}</i>',
                   escape(desc[:210],quote=False)]
            if len("\n".join(lines+block))>3800:
                lines+=["","Остальные каналы — в разделе «Источники»."]
                break
            lines+=block
        if not any(r["snapshot"] for r in active):lines+=["","Жду первую успешную проверку."]
        rows.append([button("‹ К изменениям","home"),button("Источники","sources")])
    elif action=="sources":
        lines+=["","<i>✓ проверено   ·   … ждёт   ·   ! недоступно   ·   ○ выключено</i>"]
        for r in sources:
            name,url,kind=source(r["key"])
            flag="○" if not r["enabled"] else "!" if r["failure"] else "✓" if r["checked"] else "…"
            label=name+" · "+{"price":"тарифы","channel":"канал","updates":"обновления","features":"новинки"}[kind]
            lines.append(f'{flag}  <a href="{url}">{escape(label)}</a>')
            if owner==chat:rows.append([button(("Отключить " if r["enabled"] else "Включить ")+label,"toggle:"+str(r["id"]))])
        if owner==chat:lines+=["","Добавить публичный Telegram-канал","<code>/watch @channel</code>"]
        rows.append([button("‹ К изменениям","home")])
    else:
        lines+=["","<i>Сравниваю публичные страницы каждые 6 часов. Цены показаны как на сайте, с разными периодами оплаты.</i>"]
        for e in events[:5]:
            lines+=["",datetime.fromtimestamp(e["at"],crm.ZONE).strftime("<b>%d.%m</b>  ")+line(e)]
        if not events:lines+=["","Новых изменений пока нет. Первая проверка сохраняет исходные данные."]
        if any(r["failure"] for r in active):lines+=["","Часть источников недоступна. Подробности в списке источников."]
        nav=[]
        if page:nav.append(button("‹ Назад",f"page:{page-1}"))
        if len(events)>5:nav.append(button("Дальше ›",f"page:{page+1}"))
        if nav:rows.append(nav)
        rows.append([button("Цены и новинки","today"),button("Источники","sources")])
    rows.append([tg.main_button()])
    crm.send(chat,"\n".join(lines),rows,mid)

