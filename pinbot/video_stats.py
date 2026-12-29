"""Pinterest video pins only. Keep the first observation near day one for fair comparisons."""
import datetime as dt
from html import escape
import json
import re
import zoneinfo

from . import db, stats

FIELDS = {**stats.FIELDS, "video_mrc_view": "views", "video_p95": "p95"}
KEYS = tuple(FIELDS.values())
MIN_IMPRESSIONS = 100


def setup(c):
    c.execute("""CREATE TABLE IF NOT EXISTS video_pins(id INTEGER PRIMARY KEY,
              account_id TEXT, file TEXT, pin_id TEXT, created_at REAL)""")
    c.execute("""CREATE TABLE IF NOT EXISTS video_info(account_id TEXT, pin_id TEXT,
              label TEXT, board TEXT, PRIMARY KEY(account_id,pin_id))""")
    c.execute("""CREATE TABLE IF NOT EXISTS video_measurements(
              account_id TEXT, pin_id TEXT, sample TEXT, observed REAL,
              impressions INTEGER, saves INTEGER, clicks INTEGER, outbound INTEGER, views INTEGER, p95 INTEGER,
              PRIMARY KEY(account_id,pin_id,sample))""")


def targets(c, acc):
    setup(c)
    return {str(r["pin_id"]):(r["created"],r["board"] or acc.get("board","")) for r in c.execute("""
        SELECT p.pin_id, MIN(p.created_at) created, i.board FROM video_pins p
        LEFT JOIN video_info i USING(account_id,pin_id)
        WHERE p.account_id=? AND p.pin_id IS NOT NULL AND p.pin_id!='' GROUP BY p.pin_id""",(acc["id"],))}


def store(c, account, published, found, now):
    for pid, row in found.items():
        values = (account,pid,now,*(row[k] for k in KEYS))
        c.execute("""INSERT INTO video_measurements
             (account_id,pin_id,sample,observed,impressions,saves,clicks,outbound,views,p95)
             VALUES(?,?,'latest',?,?,?,?,?,?,?) ON CONFLICT(account_id,pin_id,sample) DO UPDATE SET
             observed=excluded.observed,impressions=COALESCE(excluded.impressions,impressions),
             saves=COALESCE(excluded.saves,saves),clicks=COALESCE(excluded.clicks,clicks),
             outbound=COALESCE(excluded.outbound,outbound),views=COALESCE(excluded.views,views),
             p95=COALESCE(excluded.p95,p95)""",values)
        # Never backdate a lifetime total, and never mix different polls in a snapshot.
        age=now-published[pid][0]
        if 86400 <= age < 27*3600 and row["impressions"] is not None:
            c.execute("""INSERT OR IGNORE INTO video_measurements
              (account_id,pin_id,sample,observed,impressions,saves,clicks,outbound,views,p95)
              VALUES(?,?,'day1',?,?,?,?,?,?,?)""",values)


def rate(events, impressions):
    if events is not None and impressions:
        return round(100*events/impressions,2)


def rows(days=30):
    zone=zoneinfo.ZoneInfo(stats.load_config().get("timezone","UTC"))
    today=dt.datetime.now(zone).date()
    since=dt.datetime.combine(today-dt.timedelta(days=days-1),dt.time(),zone).timestamp() if days else 0
    with db.conn() as c:
        setup(c)
        data=c.execute("""WITH published AS (
            SELECT account_id,pin_id,MIN(created_at) AS created,MIN(file) AS file
            FROM video_pins WHERE pin_id IS NOT NULL AND pin_id!='' GROUP BY account_id,pin_id
            HAVING MIN(created_at)>=?)
            SELECT p.*,i.label,m.sample,m.observed,m.impressions,m.saves,m.clicks,m.outbound,m.views,m.p95
            FROM published p LEFT JOIN video_info i USING(account_id,pin_id)
            LEFT JOIN video_measurements m USING(account_id,pin_id)
            ORDER BY p.created DESC,p.pin_id""",(since,)).fetchall()
    result={}
    for r in data:
        pid=str(r["pin_id"])
        key=(r["account_id"],pid)
        if key not in result:
            stamp=dt.datetime.fromtimestamp(r["created"],zone).strftime("%Y-%m-%d %H:%M")
            label=(r["label"] or (r["file"] or "").split("/")[-1]).strip()
            if not label or re.fullmatch(r"(?:\d+_)?file_\d+\.\w+",label):
                label=f"Видео · {stamp[8:10]}.{stamp[5:7]} {stamp[11:]} · №{pid[-5:]}"
            result[key]={"account_id":key[0],"pin_id":pid,"title":label[:90],"time":stamp,
                         "url":f"https://www.pinterest.com/pin/{pid}/" if pid.isdecimal() else "",
                         "day1":None,"observed":None,**dict.fromkeys((*KEYS,"ctr","save_rate"))}
        if r["sample"]:
            part={k:r[k] for k in KEYS}
            part.update(ctr=rate(r["outbound"],r["impressions"]),save_rate=rate(r["saves"],r["impressions"]),
                        observed=dt.datetime.fromtimestamp(r["observed"],zone).strftime("%d.%m %H:%M"))
            if r["sample"]=="day1":
                result[key]["day1"]=part
            else:
                result[key].update(part)
    return list(result.values())


def totals(pins):
    summary=stats.summarize(pins)
    for k in ("views","p95"):
        values=[p[k] for p in pins if p[k] is not None]
        summary[k]=sum(values) if values else None
    summary["coverage"]={k:sum(p[k] is not None for p in pins) for k in KEYS}
    return summary


def ranked(pins, metric):
    eligible=[p for p in pins if (p["impressions"] or 0)>=MIN_IMPRESSIONS
              and (p[metric] or 0)>0]
    return sorted(eligible,key=lambda p:(-p[metric]/p["impressions"],-p[metric]))


def report():
    pins=rows(30)
    return {"last_fetch":json.loads(db.get_state("video_metrics_report") or "{}"),
            "published_30d":totals(pins),
            "accounts_30d":{name:totals([p for p in pins if p["account_id"]==name])
                             for name in sorted({p["account_id"] for p in pins})},
            "day1_samples":sum(p["day1"] is not None for p in pins),
            "top_by_clicks":[{k:p[k] for k in ("account_id","url","impressions","saves","outbound","ctr")}
                              for p in ranked(pins,"outbound")[:3]]}


def text(days=30,account=None):
    pins=[p for p in rows(days) if not account or p["account_id"]==account]
    heading=f"<b>Видео Pinterest · {days} дн.</b>"
    if account:
        heading+=f"\n{escape(account)}"
    if not pins:
        return heading+"\n\nЗа этот период Джарвис ещё не публиковал видео."
    t=totals(pins)
    f=stats.fmt
    def number(field):
        n=t["coverage"][field]
        suffix=f" ({n} из {len(pins)})" if 0<n<len(pins) else ""
        return f(t[field])+suffix
    lines=[heading,"",f"Роликов  ·  <b>{len(pins)}</b>     С показами  ·  {t['measured']}",
           f"Показы  ·  <b>{number('impressions')}</b>",
           f"Сохранения  ·  <b>{number('saves')}</b>",
           f"Клики по пину  ·  <b>{number('clicks')}</b>",
           f"Переходы по ссылке  ·  <b>{number('outbound')}</b>   ·   CTR {f(t['ctr'],'%')}"]
    if t['views'] is not None or t['p95'] is not None:
        lines.append(f"Просмотры MRC  ·  {number('views')}     До 95%  ·  {number('p95')}")
    def link(p):
        title=escape(p["title"][:52])
        return f'<a href="{p["url"]}">{title}</a>' if p["url"] else title
    lines+=["","<b>Что стоит повторить</b>"]
    any_leader=False
    for field,ratio,label in [("outbound","ctr","Переходы"),("saves","save_rate","Сохранения")]:
        leaders=ranked(pins,field)
        if leaders:
            any_leader=True
            best=leaders[0]
            lines.extend([f"{label} · {link(best)}",
                          f"{escape(best['account_id'])} · {f(best[field])} из {f(best['impressions'])} показов · <b>{f(best[ratio],'%')}</b>"])
    if not any_leader:
        lines.append("Пока нет роликов со 100 показами и хотя бы одним переходом или сохранением.")
    else:
        lines.append("<i>Сравнение по доле действий от показов среди роликов со 100+ показами.</i>")
    lines+=["","<b>Последние ролики</b>"]
    for p in pins[:4]:
        lines+=[f"{link(p)} · {escape(p['account_id'])}",
                f"{f(p['impressions'])} показов · {f(p['saves'])} сохр. · {f(p['outbound'])} переходов"]
    lines+=["","<i>Отбор по дате публикации. Цифры накопительные. Прочерк — нет данных.</i>"]
    if db.get_state("stats_error"):
        lines.append("Часть статистики могла устареть.")
    return "\n".join(lines)

