"""Video pins: Denis sends a video to the bot, it is published as a video pin on every account.

Pinterest v5 flow through Composio: PINTEREST_REGISTER_MEDIA -> upload the file to the returned upload_url ->
wait until PINTEREST_GET_MEDIA says "succeeded" -> PINTEREST_CREATE_PIN with media_source video_id.
"""
import logging
import time
from pathlib import Path
from typing import Any

import httpx

from . import db

log = logging.getLogger("pinbot.video_pins")


def _find(data: Any, key: str):
    """First value of `key` anywhere in a nested Composio response."""
    if isinstance(data, dict):
        if key in data and data[key] not in (None, ""):
            return data[key]
        for v in data.values():
            found = _find(v, key)
            if found not in (None, ""):
                return found
    elif isinstance(data, list):
        for v in data:
            found = _find(v, key)
            if found not in (None, ""):
                return found
    return None


def upload(acc: dict, path: Path) -> str:
    from . import composio_publisher as cp
    reg = cp._run(acc, "PINTEREST_REGISTER_MEDIA", {"media_type": "video"})
    media_id, url, params = _find(reg, "media_id"), _find(reg, "upload_url"), _find(reg, "upload_parameters") or {}
    if not (media_id and url):
        raise cp.ComposioError(f"REGISTER_MEDIA: нет media_id/upload_url в ответе {str(reg)[:300]}")
    with open(path, "rb") as f:
        r = httpx.post(url, data=params, files={"file": (path.name, f, "video/mp4")}, timeout=300)
    if r.status_code >= 300:
        raise cp.ComposioError(f"загрузка видео: HTTP {r.status_code} {r.text[:200]}")
    for _ in range(60):  # Pinterest processes the video, usually within a minute
        st = str(_find(cp._run(acc, "PINTEREST_GET_MEDIA", {"media_id": str(media_id)}), "status") or "")
        if st == "succeeded":
            return str(media_id)
        if st == "failed":
            raise cp.ComposioError("Pinterest не смог обработать видео")
        time.sleep(5)
    raise cp.ComposioError("Pinterest обрабатывает видео дольше 5 минут")


def publish(acc: dict, path: Path, caption: str = "") -> str:
    from . import composio_publisher as cp, texts
    t = texts.hook_text("", acc)
    title = (caption.strip().splitlines() or [""])[0][:100] or t.title[:100]
    desc = ((caption.strip() + "\n\n") if caption.strip() else "") + t.description
    media_id = upload(acc, path)
    args = {"board_id": cp.board_id(acc), "title": title, "description": desc[:800], "alt_text": t.alt_text[:500],
            "media_source": {"source_type": "video_id", "media_id": media_id, "cover_image_key_frame_time": 1}}
    if acc.get("link"):
        args["link"] = acc["link"]
    data = cp._run(acc, "PINTEREST_CREATE_PIN", args)
    pin_id = _find(data, "id")
    if not pin_id:
        raise cp.ComposioError(f"CREATE_PIN без id: {str(data)[:300]}")
    with db.conn() as c:
        c.execute("CREATE TABLE IF NOT EXISTS video_pins(id INTEGER PRIMARY KEY, account_id TEXT, file TEXT, "
                  "pin_id TEXT, created_at REAL)")
        c.execute("INSERT INTO video_pins(account_id,file,pin_id,created_at) VALUES(?,?,?,?)",
                  (acc["id"], path.name, str(pin_id), time.time()))
    return str(pin_id)
