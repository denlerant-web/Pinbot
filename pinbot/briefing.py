"""Moscow morning briefing. Use only locally stored observations and never send a second digest."""
from contextlib import closing
from datetime import datetime
from html import escape

from . import crm,db,memory,radar,stats,video_stats


def personal(chat,owner,now,start,end):
    from . import voice,support
    with voice.database() as c:
        reminders=c.execute("""SELECT due,body FROM voice_reminders
           WHERE workspace=? AND chat=? AND due<? ORDER BY due""",(owner,chat,end)).fetchall()
    lines=[f"<b>Личные напоминания · {len(reminders)}</b>"]
    for row in reminders[:3]:
        when=datetime.fromtimestamp(row["due"],crm.ZONE)
        label=when.strftime("%H:%M" if row["due"]>=start else "%d.%m %H:%M")
        lines.append(f"{label}  ·  "+escape(memory.excerpt(row["body"],65),quote=False))
    if len(reminders)>3:lines.append(f"<i>Ещё {len(reminders)-3} · /reminders</i>")
    with support.database() as c:
        row=c.execute("""SELECT count(h.peer) AS pending FROM support_links l
             LEFT JOIN support_chats h ON h.conn=l.conn AND h.state='open' AND h.stamp>?
             WHERE l.workspace=? AND l.uid=? AND l.enabled=1 GROUP BY l.uid""",
             (now-86400,owner,chat)).fetchone()
    if row:lines.append(f"Ждут ответа в поддержке · <b>{row['pending']}</b>")
    return lines


def pinterest(chat,owner,now,start,end):
    with closing(db.conn()) as c:
        stats._tables(c)
        video_stats.setup(c)
        photos=c.execute("""SELECT count(*) n,
            SUM(CASE WHEN src.verified IS NOT NULL OR m.impressions>0 THEN m.impressions END) imp,
            SUM(CASE WHEN src.verified IS NOT NULL OR m.saves>0 THEN m.saves END) saves,
            SUM(CASE WHEN src.verified IS NOT NULL OR m.outbound>0 THEN m.outbound END) clicks
            FROM posts p LEFT JOIN metrics m ON p.pin_id=m.pin_id
            LEFT JOIN metric_sources src ON p.pin_id=src.pin_id
            WHERE p.status='posted' AND p.created_at>=? AND p.created_at<?""",(start-86400,start)).fetchone()
        videos=c.execute("""SELECT count(*) AS n,sum(m.views) views FROM (
              SELECT account_id,pin_id FROM video_pins WHERE pin_id IS NOT NULL AND pin_id!=''
              GROUP BY account_id,pin_id HAVING min(created_at)>=? AND min(created_at)<?) p
              LEFT JOIN video_measurements m ON p.pin_id=m.pin_id AND p.account_id=m.account_id AND m.sample='latest'""",
              (start-86400,start)).fetchone()
        failed=c.execute("SELECT COUNT(*) FROM posts WHERE status='error' AND created_at>=? AND created_at<?",
                         (start-86400,start)).fetchone()[0]
    f=stats.fmt
    lines=["<b>Pinterest · публикации за вчера</b>",
           f"Фото · <b>{photos['n']}</b>   Видео · <b>{videos['n']}</b>"]
    if photos["n"]:lines.append(f"Фото · показы {f(photos['imp'])} · сохранения {f(photos['saves'])} · переходы {f(photos['clicks'])}")
    if videos["n"]:lines.append("Просмотры видео · "+f(videos["views"]))
    if photos["n"] or videos["n"]:lines.append("<i>Метрики накопительные. Прочерк — нет данных.</i>")
    if failed:lines.append(f"Неудачных публикаций · {failed}")
    if db.get_state("paused")=="1":lines.append("Автопостинг на паузе.")
    if db.get_state("stats_error"):lines.append("Часть метрик не обновилась.")
    return lines


def saved(chat,owner,now,start,end):
    with memory.database() as c:
        count=c.execute("SELECT count(*) FROM notebook WHERE workspace=? AND chat=? AND created>=? AND created<?",
                        (owner,chat,start-86400,start)).fetchone()[0]
    return [f"<b>Второй мозг</b> · сохранено вчера {count}"]


def competitors(chat,owner,now,start,end):
    sources,events=radar.report(owner,now-86400,3)
    active=[r for r in sources if r["enabled"]]
    ok=sum(bool(r["checked"] and not r["failure"] and r["checked"]>=now-86400) for r in active)
    lines=["<b>Конкуренты · за 24 часа</b>"]
    if events:
        lines.extend(radar.line(e,72) for e in events[:2])
        if len(events)>2:lines.append("Все изменения · /watch")
    elif ok:lines.append("На проверенных страницах изменений нет.")
    else:lines.append("Свежих данных пока нет.")
    if ok<len(active):lines.append(f"<i>Проверено {ok} из {len(active)} · /watch</i>")
    return lines


def sections(chat,current):
    from . import telegram_bot as tg
    owner=tg.workspace(chat)
    day=crm.stamp(current.date(),0)
    lines=[]
    for fn,label in ((personal,"Напоминания"),(pinterest,"Pinterest"),(saved,"Второй мозг"),(competitors,"Конкуренты")):
        try:
            block=fn(chat,owner,int(current.timestamp()),day,day+86400)
        except Exception:
            block=[f"<i>{label} · временно нет данных</i>"]
        lines.extend(block+[""])
    return lines

