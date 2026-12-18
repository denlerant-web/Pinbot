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


def collect(channels: list[str], limit_per_channel: int = 20) -> int:
    """Download new photos; returns how many were added."""
    folder = DATA / "photos"
    folder.mkdir(exist_ok=True)
    added = 0
    with httpx.Client(headers=UA, timeout=30, follow_redirects=True) as http, db.conn() as c:
        for ch in channels:
            html = http.get(f"https://t.me/s/{ch}").text
            for p in parse_channel_page(html)[-limit_per_channel:]:
                if c.execute("SELECT 1 FROM photos WHERE post_id=?", (p["post_id"],)).fetchone():
                    continue
                img = http.get(p["url"])
                if img.status_code != 200:
                    continue
                prompt = fetch_prompt(http, p["post_id"].split("#")[0], p["caption"])
                path = folder / (p["post_id"].replace("/", "_").replace("#", "_") + ".jpg")
                path.write_bytes(img.content)
                c.execute("INSERT INTO photos(channel,post_id,url,caption,path,fetched_at,prompt) VALUES(?,?,?,?,?,?,?)",
                          (ch, p["post_id"], p["url"], p["caption"], str(path), time.time(), prompt))
                added += 1
    return added
