"""Private Telegram Mini App. The public HTML shell contains no account data."""
import datetime as dt
import hashlib
import hmac
import json
import time
from pathlib import Path
from urllib.parse import parse_qsl
from zoneinfo import ZoneInfo

from starlette.concurrency import run_in_threadpool
from starlette.responses import HTMLResponse, JSONResponse

from . import db, stats, telegram_bot
from .settings import load_config

HEADERS = {"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer",
           "X-Content-Type-Options": "nosniff"}


def authorized(raw: str) -> bool:
    # https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app
    token = telegram_bot.token()
    if not raw or len(raw) > 8192 or not token:
        return False
    try:
        pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=True, max_num_fields=40)
        values = dict(pairs)
        if len(values) != len(pairs):
            return False
        signature = values.pop("hash")
        check = "\n".join(f"{key}={values[key]}" for key in sorted(values))
        key = hmac.digest(b"WebAppData", token.encode(), hashlib.sha256)
        if not hmac.compare_digest(hmac.digest(key, check.encode(), hashlib.sha256).hex(), signature):
            return False
        if not -30 <= time.time() - int(values["auth_date"]) <= 900:
            return False
        uid = json.loads(values["user"])["id"]
        return type(uid) is int and uid > 0 and str(uid) == telegram_bot.owner()
    except (ValueError, KeyError, TypeError):
        return False


def snapshot():
    cfg = load_config()
    zone = ZoneInfo(cfg.get("timezone", "UTC"))
    now = dt.datetime.now(zone)
    fields = ("account_id", "title", "url", "time", "board", "format", "variant", *stats.COUNTERS)
    pins = [{k: row[k] for k in fields} for row in stats.rows(30)]
    updated = db.get_state("stats_updated")
    return {"accounts": [a["id"] for a in cfg["accounts"]], "mode": telegram_bot._mode(),
            "today": now.date().isoformat(), "pins": pins, "timezone": zone.key,
            "updated": dt.datetime.fromtimestamp(float(updated), zone).strftime("%d.%m %H:%M") if updated else None,
            "warning": bool(db.get_state("stats_error"))}


async def page(request):
    return HTMLResponse(Path(__file__).with_name("miniapp.html").read_text(encoding="utf-8"),
                        headers={**HEADERS, "Content-Security-Policy":
                                 "default-src 'none'; script-src 'self' https://telegram.org; "
                                 "style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; form-action 'none'; "
                                 "img-src https://*.telesco.pe https://*.telegram-cdn.org; "
                                 "media-src https://*.telesco.pe https://*.telegram-cdn.org"})


async def script(request):
    from starlette.responses import FileResponse
    return FileResponse(Path(__file__).with_name("miniapp.js"), media_type="application/javascript", headers=HEADERS)


async def data(request):
    raw = request.headers.get("X-Telegram-Init-Data", "")
    if not await run_in_threadpool(authorized, raw):
        return JSONResponse({"error":"forbidden"}, status_code=403, headers=HEADERS)
    return JSONResponse(await run_in_threadpool(snapshot), headers=HEADERS)


async def feed(request):
    from . import trends
    if not await run_in_threadpool(authorized, request.headers.get("X-Telegram-Init-Data","")):
        return JSONResponse({"error":"forbidden"}, status_code=403, headers=HEADERS)
    try:
        body = bytearray()
        async for part in request.stream():
            body.extend(part)
            if len(body)>1024:
                raise ValueError
        if body:
            await run_in_threadpool(trends.change,json.loads(body))
            return JSONResponse({"ok":True},headers=HEADERS)
    except (ValueError,TypeError):
        return JSONResponse({"error":"invalid"},status_code=400,headers=HEADERS)
    headers = {**HEADERS, "Vary":"Accept-Encoding"}
    if "gzip" in request.headers.get("accept-encoding",""):
        from starlette.responses import Response
        return Response(await run_in_threadpool(trends.compressed_payload),media_type="application/json",
                        headers={**headers,"Content-Encoding":"gzip"})
    return JSONResponse(await run_in_threadpool(trends.payload),headers=headers)
