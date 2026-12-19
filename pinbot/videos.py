"""Watch public Telegram channels for new videos and forward each one to Denis's Telegram group.

Channels are added in the bot ("🎬 Видео-каналы"); the group is the one Denis adds the bot to. Each new video is
sent with its channel, views and a link; if Telegram cannot take the file by URL, the post link is sent instead.
"""
import json
import logging
import re
import time

import httpx
from bs4 import BeautifulSoup

from . import db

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
        video = msg.select_one("video")
        text_el = msg.select_one(".tgme_widget_message_text")
        views = msg.select_one(".tgme_widget_message_views")
        dur = msg.select_one(".message_video_duration")
        out.append({"post": msg["data-post"], "src": video.get("src", "") if video else "",
                    "caption": text_el.get_text(" ", strip=True) if text_el else "",
                    "views": views.get_text(strip=True) if views else "",
                    "duration": dur.get_text(strip=True) if dur else ""})
    return out


def _seen(c) -> None:
    c.execute("CREATE TABLE IF NOT EXISTS videos_seen(post TEXT PRIMARY KEY, channel TEXT, sent_at REAL, status TEXT)")


def check(first_run_send: int = 2) -> int:
    """Send every video that appeared since the last check. A newly added channel sends only its last
    `first_run_send` videos, so adding a channel does not flood the group."""
    from . import telegram_bot as tg
    group = db.get_state("video_group")
    if not group or not tg.token():
        return 0
    new, errors = [], []
    with httpx.Client(headers=UA, timeout=30, follow_redirects=True) as http:
        for ch in channels():
            try:
                vids = parse_videos(http.get(f"https://t.me/s/{ch}").text)
            except Exception as e:
                errors.append(f"{ch}: {str(e)[:80]}")
                continue
            with db.conn() as c:
                _seen(c)
                known = c.execute("SELECT COUNT(*) FROM videos_seen WHERE channel=?", (ch,)).fetchone()[0]
                fresh = [v for v in vids if not c.execute("SELECT 1 FROM videos_seen WHERE post=?",
                                                          (v["post"],)).fetchone()]
                if not known:  # first look at this channel: remember the history, send only the latest few
                    for v in fresh[:-first_run_send] if first_run_send else fresh:
                        c.execute("INSERT OR IGNORE INTO videos_seen VALUES(?,?,?,?)", (v["post"], ch, time.time(), "old"))
                    fresh = fresh[-first_run_send:] if first_run_send else []
            new += [(ch, v) for v in fresh]
    db.set_state("videos_error", "; ".join(errors)[:300])
    sent = 0
    for ch, v in new:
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
    return sent
