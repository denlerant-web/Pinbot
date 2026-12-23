"""Index public video posts. Keep counters per post, owner choices per clip."""
import datetime as dt
import hashlib
import gzip
import json
import io
import re
import statistics
import time
from collections import defaultdict
from urllib.parse import urlsplit

from PIL import Image, ImageStat

from . import db

DAY = 86400
POST = re.compile(r"[a-zA-Z0-9_]{4,32}/[0-9]{1,14}")
START, END = 32768, 98304


def setup(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS clips (
      post TEXT PRIMARY KEY COLLATE NOCASE, channel TEXT, cluster TEXT, origin TEXT,
      title TEXT, published INTEGER, updated INTEGER, seconds INTEGER,
      views INTEGER, poster TEXT, src TEXT, fingerprint TEXT, frame TEXT, attempted INTEGER,
      sequence TEXT, rate INTEGER, saved INTEGER DEFAULT 0, used INTEGER DEFAULT 0, alerted INTEGER DEFAULT 0);
    CREATE INDEX IF NOT EXISTS clip_origin ON clips(origin);
    CREATE INDEX IF NOT EXISTS clip_cluster ON clips(cluster);
    CREATE INDEX IF NOT EXISTS clip_fingerprint ON clips(fingerprint);
    CREATE INDEX IF NOT EXISTS clip_duration ON clips(seconds);
    CREATE TABLE IF NOT EXISTS clip_samples (
      post TEXT COLLATE NOCASE, at INTEGER, views INTEGER, PRIMARY KEY(post,at));
    CREATE INDEX IF NOT EXISTS sample_time ON clip_samples(at);
    """)


def cdn(url):
    try:
        p = urlsplit(url or "")
        if p.scheme == "https" and re.fullmatch(r"cdn\d{1,3}\.(?:telesco\.pe|telegram-cdn\.org)", p.netloc):
            return url
    except ValueError:
        pass
    return ""


def count(value):
    m = re.fullmatch(r"(\d{1,12}(?:[.,]\d{1,4})?)([KMBКМ]?)", "".join(value.upper().split()))
    if m:
        return round(float(m[1].replace(",", ".")) * {"":1, "K":1000, "К":1000, "M":10**6,
                                                       "М":10**6, "B":10**9}[m[2]])


def duration(text):
    if re.fullmatch(r"\d{1,3}(?::[0-5]\d){1,2}", text):
        return sum(int(part) * 60**i for i, part in enumerate(reversed(text.split(":"))))


def published(value, fallback):
    try:
        return int(dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())
    except (ValueError, AttributeError, OSError, OverflowError):
        return fallback


def sample(data):
    # Skip common MP4 headers, reject padding and short reads.
    if len(data) == END-START and len(set(data)) >= 128:
        return hashlib.sha256(data).hexdigest()


def frame(data):
    # Perceptual signature of Telegram's preview frame. Ignore blank title cards.
    with Image.open(io.BytesIO(data), formats=["JPEG", "PNG","WEBP"]) as im:
        if im.width * im.height > 4_000_000:
            return
        small = im.convert("L").resize((17, 16), Image.Resampling.LANCZOS)
        if ImageStat.Stat(small).stddev[0] < 22:
            return
        bits = sum((small.getpixel((x,y)) > small.getpixel((x+1,y))) << (x+16*y)
                   for y in range(16) for x in range(16))
        if 48 < bits.bit_count() < 208:
            return f"{bits:064x}"


def signatures(http, v):
    result = {}
    for key, name, start, end, fn in (("src","fingerprint",START,END,sample),
                                      ("poster","frame",0,384*1024,frame)):
        url = cdn(v.get(key))
        if not url:
            continue
        try:
            with http.stream("GET", url, headers={"Range":f"bytes={start}-{end-1}","Accept-Encoding":"identity"},
                             timeout=5, follow_redirects=False) as r:
                if r.status_code not in (200, 206):
                    continue
                if r.status_code == 206 and not r.headers.get("Content-Range","").startswith(f"bytes {start}-"):
                    continue
                chunk = bytearray()
                offset = 0 if r.status_code == 206 else start
                for buf in r.iter_bytes(16384):
                    chunk.extend(buf)
                    if len(chunk) >= end-start+offset:
                        break
                result[name] = fn(bytes(chunk[offset:offset+end-start]))
        except Exception:
            # Missing/expired CDN media must not prevent indexing the public post.
            continue
    return result


def group(c, post, origin, fingerprint, thumb, seconds, title, matched=None):
    row = c.execute("""SELECT cluster FROM clips WHERE post!=? AND
                       (post=? OR origin=? OR fingerprint=? OR post=?)
                       ORDER BY published LIMIT 1""", (post,origin,origin,fingerprint,matched)).fetchone()
    if row:
        return row[0]
    if thumb and seconds:
        for r in c.execute("SELECT cluster,frame,title,sequence FROM clips WHERE seconds=? AND frame IS NOT NULL AND post!=?",
                           (seconds,post)):
            distance = (int(thumb,16) ^ int(r["frame"],16)).bit_count()
            # A common intro is weak evidence. Require matching descriptive text for re-encodes.
            same_text = len(title) >= 24 and title[:100].casefold() == r["title"][:100].casefold()
            if distance <= 8 and same_text and not r["sequence"]:
                return r["cluster"]
    return post.lower()


def ingest(c, ch, v, now):
    post = v["post"]
    old = c.execute("SELECT * FROM clips WHERE post=?", (post,)).fetchone()
    origin = v.get("origin") or post.lower()
    views, seconds = count(v["views"]), duration(v["duration"])
    title = v["caption"][:460]
    def previous(key):
        return v.get(key) or (old[key] if old else None)
    fingerprint, thumb = previous("fingerprint"), previous("frame")
    if old and not v.get("attempted"):
        cluster = old["cluster"]
    else:
        cluster = group(c, post, origin, fingerprint, thumb, seconds, title,v.get("matched"))
    if old:
        # Keep the existing identity unless there is new, stronger evidence.
        if cluster == post.lower() or old["cluster"] != post.lower():
            cluster = old["cluster"]
        elif cluster != old["cluster"]:
            combine(c, old["cluster"], cluster)
    rate = None
    if views is not None:
        before = c.execute("""SELECT * FROM clip_samples WHERE post=? AND at BETWEEN ? AND ?
                              ORDER BY abs(at-?) LIMIT 1""", (post, now-5400, now-480, now-3600)).fetchone()
        if before and views >= before["views"]:
            rate = round((views-before["views"])*3600/(now-before["at"]))
        c.execute("INSERT OR REPLACE INTO clip_samples VALUES(?,?,?)", (post,now,views))
    c.execute("""INSERT INTO clips(post,channel,cluster,origin,title,published,updated,seconds,views,poster,
                 src,fingerprint,frame,attempted,rate) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                 ON CONFLICT(post) DO UPDATE SET title=excluded.title, updated=excluded.updated,
                 views=COALESCE(excluded.views,clips.views), rate=excluded.rate, src=excluded.src,
                 poster=excluded.poster, seconds=COALESCE(excluded.seconds,clips.seconds),
                 fingerprint=excluded.fingerprint, frame=excluded.frame, attempted=excluded.attempted""",
              (post,ch,cluster,origin,title,published(v.get("date"),now),now,seconds,views,
               cdn(v.get("poster")),cdn(v.get("src")),fingerprint,thumb,previous("attempted"),rate))
    if v.get("sequence"):
        c.execute("UPDATE clips SET sequence=? WHERE post=?", (v["sequence"],post))
    return cluster


def combine(c, source, target):
    c.execute("UPDATE clips SET cluster=? WHERE cluster=?", (target,source))


def already_sent(c, post):
    return c.execute("""SELECT 1 FROM clips a JOIN clips b ON a.cluster=b.cluster
                        JOIN videos_seen s ON b.post=s.post COLLATE NOCASE
                        WHERE a.post=? AND s.status IN ('sent','link') LIMIT 1""", (post,)).fetchone()


def cleanup(c, now):
    c.execute("DELETE FROM clip_samples WHERE at<?", (now-7200,))
    c.execute("""DELETE FROM clips WHERE updated<? AND cluster NOT IN
              (SELECT cluster FROM clips WHERE saved=1 OR used=1 OR updated>=?)""", (now-30*DAY,now-30*DAY))


def listing(now=None):
    now = now or int(time.time())
    with db.conn() as c:
        setup(c)
        rows = [dict(r) for r in c.execute("SELECT * FROM clips ORDER BY published DESC")]
    groups, baseline = defaultdict(list), defaultdict(list)
    for r in rows:
        groups[r["cluster"]].append(r)
        if r["views"] is not None and r["published"] >= now-30*DAY:
            baseline[r["channel"]].append(r)
    result = []
    for cluster, posts in groups.items():
        sources = []
        for r in posts:
            peers = [p["views"] for p in baseline[r["channel"]][:31] if p["cluster"] != cluster][:30]
            typical = statistics.median(peers) if len(peers) >= 5 else None
            ratio = round(r["views"]/typical,2) if typical and r["views"] is not None else None
            recent = now-r["updated"] < 1800
            sources.append(dict(post=r["post"], channel=r["channel"], published=r["published"],
                                updated=r["updated"], views=r["views"], rate=r["rate"] if recent else None,
                                ratio=ratio, seconds=r["seconds"], title=r["title"][:220],
                                poster=r["poster"], src=r["src"]))
        result.append(dict(id=cluster, sources=sources,
                           **{key:any(p[key] for p in posts) for key in ("saved","used","alerted")}))
    return result


def summary():
    with db.conn() as c:
        setup(c)
        result = dict(c.execute("""SELECT count(*) posts,count(distinct cluster) unique_clips,
                    count(views) measured,count(rate) rates,count(fingerprint) sampled,
                    count(frame) frames,count(nullif(sequence,'')) sequences,count(nullif(src,'')) playable,count(nullif(poster,'')) covers,
                    count(distinct channel) sources,max(updated) updated FROM clips""").fetchone())
        result["last_scan"] = db.get_state("trend_updated")
        return result


def change(payload):
    from . import videos
    if not isinstance(payload,dict) or not isinstance(payload.get("id"),str):
        raise ValueError
    action, key, value = payload.get("action"),payload["id"],payload.get("value")
    if type(value) is not bool:
        raise ValueError
    if action == "alerts":
        db.set_state("trend_alerts",int(value))
    elif action == "channel":
        ch = videos.channel_name(key)
        if not ch or not key or len(key)>100 or ch.lower() in ("joinchat","addstickers","proxy","share"):
            raise ValueError
        channels = {v.lower():v for v in videos.channels()}
        if value:
            channels[ch.lower()] = ch
        else:
            channels.pop(ch.lower(),None)
        videos.set_channels(list(channels.values()))
    elif action in ("saved","used") and POST.fullmatch(key):
        with db.conn() as c:
            setup(c)
            if not c.execute(f"UPDATE clips SET {action}=? WHERE cluster=?", (int(value),key)).rowcount:
                raise ValueError
    else:
        raise ValueError


def payload():
    from . import videos
    return dict(items=listing(),channels=videos.channels(),alerts=db.get_state("trend_alerts")=="1",
                updated=db.get_state("trend_updated"), warning=bool(db.get_state("videos_error")))


def compressed_payload():
    body = json.dumps(payload(),ensure_ascii=False,separators=(",",":"),allow_nan=False).encode()
    return gzip.compress(body,compresslevel=3)


def alert():
    if db.get_state("trend_alerts") != "1":
        return
    from . import telegram_bot as tg
    if not tg.owner() or time.time()-float(db.get_state("trend_last_alert") or 0) < 3600:
        return
    candidates = [(s["rate"],item["id"],s["post"]) for item in listing() if not item["alerted"]
                  and not item["used"] for s in item["sources"]
                  if (s["rate"] or 0) >= 1000 and (s["ratio"] or 0) >= 2]
    if candidates:
        rate, key, post = max(candidates)
        tg.send(f"🔥 Быстро растёт · ≈ +{rate:,} просмотров/ч\nhttps://t.me/{post}")
        with db.conn() as c:
            c.execute("UPDATE clips SET alerted=1 WHERE cluster=?", (key,))
        db.set_state("trend_last_alert",time.time())
