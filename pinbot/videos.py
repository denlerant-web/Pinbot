"""Watch public Telegram channels for new videos and forward each one to Denis's Telegram group.

Channels are added in the bot ("🎬 Видео-каналы"); the group is the one Denis adds the bot to. Each new video is
sent with its channel, views and a link; if Telegram cannot take the file by URL, the post link is sent instead.
"""
from concurrent.futures import ThreadPoolExecutor
import json
import logging
import re
import threading
import time

import httpx
from bs4 import BeautifulSoup

from . import db, trends, motion

log = logging.getLogger("pinbot.videos")
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131 Safari/537.36"}


def channels() -> list[str]:
    return json.loads(db.get_state("video_channels") or "[]")


def set_channels(chs: list[str]) -> None:
    db.set_state("video_channels", json.dumps(list(dict.fromkeys(chs))))


def channel_name(text: str) -> str:
    """'https://t.me/s/name', 't.me/name/123', '@name' or 'name' -> 'name'."""
    t = text.strip()
    t = re.sub(r"^(https?://)?(www\.)?(t\.me|telegram\.me)/(s/)?", "", t).lstrip("@")
    name = t.split("/")[0].split("?")[0]
    return name if re.fullmatch(r"[A-Za-z0-9_]{4,32}", name) else ""


def parse_videos(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for msg in soup.select(".tgme_widget_message[data-post]"):
        if not (msg.select_one(".tgme_widget_message_video_player") or msg.select_one("video")
                or msg.select_one(".tgme_widget_message_roundvideo_player")):
            continue
        video = msg.select_one("video.js-message_video") or msg.select_one("video")
        if not trends.POST.fullmatch(msg["data-post"]):
            continue
        published = msg.select_one("time[datetime]")
        thumb = msg.select_one(".tgme_widget_message_video_thumb")
        style = thumb.get("style","") if thumb else ""
        cover = re.search(r"""https://[^'")\s]+""", style)
        fwd = msg.select_one(".tgme_widget_message_forwarded_from a[href], a.tgme_widget_message_forwarded_from")
        origin = fwd.get("href","").removeprefix("https://t.me/") if fwd else ""
        text_el = msg.select_one(".tgme_widget_message_text")
        views = msg.select_one(".tgme_widget_message_views")
        dur = msg.select_one(".message_video_duration")
        out.append({"post": msg["data-post"], "src": video.get("src", "") if video else "",
                    "date": published.get("datetime") if published else None,
                    "poster": cover[0] if cover else (video.get("poster","") if video else ""),
                    "origin": origin.lower() if trends.POST.fullmatch(origin) else None,
                    "caption": text_el.get_text(" ", strip=True) if text_el else "",
                    "views": views.get_text(strip=True) if views else "",
                    "duration": dur.get_text(strip=True) if dur else ""})
    return out


def _seen(c) -> None:
    c.execute("CREATE TABLE IF NOT EXISTS videos_seen(post TEXT PRIMARY KEY, channel TEXT, sent_at REAL, status TEXT)")


def _index(ch, vids, pool, http):
    now = int(time.time())
    work = []
    with db.conn() as c:
        for v in vids:
            r = c.execute("SELECT fingerprint,frame,attempted FROM clips WHERE post=?", (v["post"],)).fetchone()
            need = not r or (not r["fingerprint"] and v["src"]) or (not r["frame"] and v.get("poster"))
            if need and (not r or now-(r["attempted"] or 0) > 86400):
                v["attempted"] = now
                work.append((v,pool.submit(trends.signatures,http,v)))
    for v,job in work:
        v.update(job.result())
    with db.conn() as c:
        for v in vids:
            if v.get("frame"):
                c.commit()  # Never hold a SQLite write transaction during network I/O.
                motion.compare(http,v)
            trends.ingest(c,ch,v,now)


_checking = threading.Lock()


def check(first_run_send: int = 2, *, index_only=False) -> int:
    if not _checking.acquire(blocking=False):
        return 0
    try:
        return _check(first_run_send, index_only)
    finally:
        _checking.release()


def _check(first_run_send, index_only):
    """Refresh counters for every visible video. Only the scheduled run may forward new clips."""
    from . import telegram_bot as tg
    group = db.get_state("video_group")
    forward = not index_only and group and tg.token()
    new, errors = [], []
    with db.conn() as c:
        trends.setup(c)
        _seen(c)
        trends.cleanup(c,int(time.time()))
    with httpx.Client(headers=UA,timeout=12,follow_redirects=True) as http, ThreadPoolExecutor(4) as pool:
        for ch in channels():
            try:
                response = http.get(f"https://t.me/s/{ch}")
                if getattr(response,"status_code",200) != 200:
                    raise RuntimeError("Channel unavailable")
                vids = parse_videos(response.text)
                _index(ch,vids,pool,http)
            except Exception as e:
                log.warning("video scan %s: %s", ch, type(e).__name__)
                errors.append(f"{ch}: {type(e).__name__}")
                continue
            if not forward:
                continue
            with db.conn() as c:
                known = c.execute("SELECT 1 FROM videos_seen WHERE channel=? COLLATE NOCASE LIMIT 1", (ch,)).fetchone()
                fresh = [v for v in vids if not c.execute("SELECT 1 FROM videos_seen WHERE post=? COLLATE NOCASE",
                                                          (v["post"],)).fetchone()]
                if not known:
                    for v in fresh[:-first_run_send] if first_run_send else fresh:
                        c.execute("INSERT OR IGNORE INTO videos_seen VALUES(?,?,?,?)", (v["post"], ch, time.time(), "old"))
                    fresh = fresh[-first_run_send:] if first_run_send else []
            new += [(ch, v) for v in fresh]
    db.set_state("videos_error", "; ".join(errors)[:300])
    db.set_state("trend_updated",int(time.time()))
    if index_only:
        return 0
    sent = 0
    for ch, v in new:
        with db.conn() as c:
            if trends.already_sent(c,v["post"]):
                c.execute("INSERT OR IGNORE INTO videos_seen VALUES(?,?,?,?)", (v["post"],ch,time.time(),"duplicate"))
                continue
        link = f"https://t.me/{v['post']}"
        caption = (f"🎬 @{ch}" + (f" · 👁 {v['views']}" if v["views"] else "")
                   + (f" · ⏱ {v['duration']}" if v["duration"] else "")
                   + (f"\n\n{v['caption'][:700]}" if v["caption"] else "") + f"\n\n{link}")
        status = "sent"
        try:
            if not v["src"]:
                raise RuntimeError("no direct video url")
            tg._call("sendVideo", chat_id=group, video=v["src"], caption=caption[:1024])
        except Exception:
            try:  # too big or no direct link: the post link shows the video in Telegram
                tg._call("sendMessage", chat_id=group, text=caption[:4000])
                status = "link"
            except Exception as e:
                status = "error"
                db.set_state("videos_error", f"send: {str(e)[:200]}")
        with db.conn() as c:
            _seen(c)
            c.execute("INSERT OR REPLACE INTO videos_seen VALUES(?,?,?,?)", (v["post"], ch, time.time(), status))
        sent += status != "error"
        time.sleep(1.5)  # stay well under Telegram's group rate limit
    trends.alert()
    return sent
