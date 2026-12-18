"""Collect photos from public Telegram channels via the public web preview t.me/s/<channel>.

No Telegram login is needed. A private channel would need a bot added as admin instead (not built yet).
"""
import re
import time

import httpx
from bs4 import BeautifulSoup

from . import db
from .settings import DATA

UA = {"User-Agent": "Mozilla/5.0 (compatible; pinbot/0.1)"}
BG = re.compile(r"background-image:url\('([^']+)'\)")


def parse_channel_page(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for msg in soup.select(".tgme_widget_message[data-post]"):
        text_el = msg.select_one(".tgme_widget_message_text")
        caption = text_el.get_text(" ", strip=True) if text_el else ""
        for i, wrap in enumerate(msg.select("a.tgme_widget_message_photo_wrap")):
            m = BG.search(wrap.get("style", ""))
            if m:
                out.append({"post_id": f'{msg["data-post"]}#{i}', "url": m.group(1), "caption": caption})
    return out


def parse_first_comment(html: str, exclude: str = "") -> str:
    """First comment in the discussion widget: in this channel the prompt is posted there.

    GUESS: the widget reuses the message text class; checked on the server on the first run.
    """
    soup = BeautifulSoup(html, "html.parser")
    for el in soup.select(".tgme_widget_message_text, .js-message_text"):
        text = el.get_text(" ", strip=True)
        if text and text != exclude and len(text) > 40:
            return text
    return ""


def fetch_prompt(http: httpx.Client, post: str, caption: str) -> str:
    url = f"https://t.me/{post}?embed=1&discussion=1&comments_limit=5"
    try:
        return parse_first_comment(http.get(url).text, caption)
    except httpx.HTTPError:
        return ""


def _page(http: httpx.Client, ch: str, before: int | None) -> tuple[list[dict], int | None]:
    """Photos on one page of the channel, and the oldest post id on that page."""
    url = f"https://t.me/s/{ch}" + (f"?before={before}" if before else "")
    html = http.get(url).text
    ids = [int(m) for m in re.findall(r'data-post="[^"/]+/(\d+)"', html)]
    return parse_channel_page(html), (min(ids) if ids else None)


def collect(channels: list[str], max_pages: int = 60) -> int:
    """Download new photos. Walks back through the channel history (t.me/s/<ch>?before=<id>)
    until it reaches posts it already has, or max_pages pages (about 20 posts each)."""
    folder = DATA / "photos"
    folder.mkdir(exist_ok=True)
    added = 0
    with httpx.Client(headers=UA, timeout=30, follow_redirects=True) as http, db.conn() as c:
        for ch in channels:
            before, seen_old = None, 0
            for _ in range(max_pages):
                items, oldest = _page(http, ch, before)
                if oldest is None:
                    break
                for p in items:
                    if c.execute("SELECT 1 FROM photos WHERE post_id=?", (p["post_id"],)).fetchone():
                        seen_old += 1
                        continue
                    img = http.get(p["url"])
                    if img.status_code != 200:
                        continue
                    prompt = fetch_prompt(http, p["post_id"].split("#")[0], p["caption"])
                    path = folder / (p["post_id"].replace("/", "_").replace("#", "_") + ".jpg")
                    path.write_bytes(img.content)
                    c.execute("INSERT INTO photos(channel,post_id,url,caption,path,fetched_at,prompt) "
                              "VALUES(?,?,?,?,?,?,?)",
                              (ch, p["post_id"], p["url"], p["caption"], str(path), time.time(), prompt))
                    c.commit()
                    added += 1
                    time.sleep(0.3)
                done_back = db.get_state(f"backfilled:{ch}") == "1"
                if (done_back and seen_old) or oldest <= 1:
                    break
                before = oldest
            db.set_state(f"backfilled:{ch}", "1")
    return added
