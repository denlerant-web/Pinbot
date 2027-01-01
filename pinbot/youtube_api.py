"""YouTube-only Composio connection. Never reuse a Pinterest/consumer connection."""

import json
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from . import composio_publisher as cp
from . import motion

UPLOAD = "YOUTUBE_UPLOAD_VIDEO"
LIMIT = 20 * 1024 * 1024
PRIVACY = {"private": "Только я", "unlisted": "По ссылке", "public": "Для всех"}


class Issue(Exception):
    """Fixed local reason, never an upstream body."""


def client(*, timeout=150.0):
    if not cp.project_key():
        raise Issue("project")
    from composio import Composio

    return Composio(
        api_key=cp.project_key(), toolkit_versions={"youtube": "latest"}, max_retries=0, timeout=timeout
    )


def authorize(user):
    link = client().toolkits.authorize(user_id=user, toolkit="youtube").redirect_url
    parts = urlsplit(link or "")
    host = parts.hostname or ""
    if (
        parts.scheme != "https"
        or parts.username
        or parts.password
        or not (host == "composio.dev" or host.endswith(".composio.dev") or host == "accounts.google.com")
    ):
        raise Issue("auth")
    return link


def unpack(data):
    for _ in range(5):
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except ValueError:
                break
        elif isinstance(data, dict):
            if any(k in data for k in ("items", "id", "videoId", "video_id")):
                break
            key = next((k for k in ("response_data", "data", "response", "video") if k in data), None)
            if not key:
                break
            data = data[key]
        else:
            break
    return data


def execute(api, connection, slug, args):
    result = api.tools.execute(
        slug,
        args,
        user_id=connection["uid"],
        connected_account_id=connection["ca"],
        dangerously_skip_version_check=True,
    )
    if not result.get("successful"):
        problem = Issue("provider")
        if slug == "YOUTUBE_LIST_CHANNELS":
            from .shorts_diagnostics import classify

            problem.diagnosis = classify([result.get("error"), result.get("data")])
        raise problem
    return unpack(result.get("data"))


def channel(api, connection):
    data = execute(
        api, connection, "YOUTUBE_LIST_CHANNELS", {"part": "id,snippet", "mine": True, "maxResults": 2}
    )
    items = data.get("items", []) if isinstance(data, dict) else data
    if not isinstance(items, list) or len(items) != 1:
        raise Issue("channel")
    cid = items[0].get("id", "")
    if not re.fullmatch(r"UC[\w-]{22}", cid, re.ASCII):
        raise Issue("channel")
    title = (items[0].get("snippet") or {}).get("title") or cid
    return cid, str(title)[:100]


def discover(uid):
    api = client()
    items = api.connected_accounts.list(
        toolkit_slugs=["youtube"], user_ids=[uid], statuses=["ACTIVE"]
    ).items
    matches = [acc for acc in items if acc.user_id == uid and acc.status == "ACTIVE"]
    if len(matches) != 1:
        raise Issue("pending")
    link = {"ca": matches[0].id, "uid": uid}
    link["channel"], link["name"] = channel(api, link)
    return link


def inspect(path):
    # Check the display orientation after auto-rotation and the container
    # duration. Documents sent as files often lack Telegram video metadata.
    cmd = [
        motion.decoder(),
        "-nostdin",
        "-hide_banner",
        "-v",
        "info",
        "-xerror",
        "-protocol_whitelist",
        "file",
        "-max_alloc",
        "67108864",
        "-threads",
        "1",
        "-filter_threads",
        "1",
        "-f",
        "mov",
        "-enable_drefs",
        "0",
        "-i",
        str(path),
        "-map",
        "0:v:0",
        "-an",
        "-sn",
        "-dn",
        "-vf",
        "showinfo",
        "-frames:v",
        "1",
        "-f",
        "null",
        "-",
    ]
    try:
        log = subprocess.run(
            cmd,
            check=True,
            timeout=20,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            env={"LANG": "C"},
        ).stderr.decode("utf8", "replace")
    except (OSError, subprocess.SubprocessError):
        raise Issue("format") from None
    d = re.search(r"(?m)^\s*Duration: (\d+):(\d+):([\d.]+),", log)
    size = re.search(r"(?m)^\[Parsed_showinfo_[^\n]*?\bsar:(\d+)/(\d+)\s+s:(\d+)x(\d+)", log)
    if not d or not size:
        raise Issue("format")
    seconds = int(d[1]) * 3600 + int(d[2]) * 60 + float(d[3])
    num, den, w, h = map(int, size.groups())
    if not 0 < seconds <= 180 or w * (num or 1) > h * (den or 1):
        raise Issue("format")


def upload_file(api, path):
    # Explicit, single-file SDK upload. No Telegram token URL, public hosting,
    # automatic downloads, or client-supplied path.
    from composio.core.models._files import FileUploadable

    file = Path(path).resolve()
    return FileUploadable.from_path(
        client=api._client, file=file, tool=UPLOAD, toolkit="youtube", file_upload_allowlist=[file.parent]
    ).model_dump()


def upload(api, link, job, media):
    args = {
        "title": job["title"],
        "description": job["description"],
        "tags": ["Shorts"],
        "categoryId": "22",
        "privacyStatus": job["privacy"],
        "videoFilePath": media,
    }
    result = execute(api, link, UPLOAD, args)
    vid = (
        result
        if isinstance(result, str)
        else next((result.get(k) for k in ("videoId", "video_id", "id") if result.get(k)), None)
    )
    if not isinstance(vid, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{11}", vid):
        raise Issue("unknown")
    return vid


def visibility(api, link, vid):
    result = execute(
        api, link, "YOUTUBE_GET_VIDEO_DETAILS_BATCH", {"id": [vid], "parts": ["snippet", "status"]}
    )
    items = result.get("items", []) if isinstance(result, dict) else result
    for v in items:
        if v.get("id") == vid and v.get("snippet", {}).get("channelId") == link["channel"]:
            status = v.get("status", {})
            if status.get("uploadStatus") in ("failed", "rejected", "deleted"):
                return "rejected"
            return status.get("privacyStatus", "")
    return ""
