"""Private Telegram Mini App. The public HTML shell contains no account data."""
import datetime as dt
import hashlib
import hmac
import json
import sqlite3
import time
from pathlib import Path
from urllib.parse import parse_qsl
from zoneinfo import ZoneInfo

from starlette.concurrency import run_in_threadpool
from starlette.responses import FileResponse, HTMLResponse, JSONResponse

from . import db, stats, telegram_bot, crm
from .settings import load_config

HEADERS = {"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer",
           "X-Content-Type-Options": "nosniff"}


def _workspace(raw: str):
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
        return type(uid) is int and uid > 0 and telegram_bot.workspace(uid)
    except (ValueError, KeyError, TypeError):
        return False


def authorized(raw: str) -> bool:
    return bool(_workspace(raw))


def snapshot():
    from . import video_stats
    cfg = load_config()
    zone = ZoneInfo(cfg.get("timezone", "UTC"))
    now = dt.datetime.now(zone)
    fields = ("account_id", "title", "url", "time", "board", "format", "variant", *stats.COUNTERS)
    pins = [{k: row[k] for k in fields} for row in stats.rows(30)]
    updated = db.get_state("stats_updated")
    return {"accounts": [a["id"] for a in cfg["accounts"]], "mode": telegram_bot._mode(),
            "today": now.date().isoformat(), "pins": pins, "videoPins": video_stats.rows(30), "timezone": zone.key,
            "updated": dt.datetime.fromtimestamp(float(updated), zone).strftime("%d.%m %H:%M") if updated else None,
            "warning": bool(db.get_state("stats_error"))}


async def page(request):
    return HTMLResponse(Path(__file__).with_name("miniapp.html").read_text(encoding="utf-8"),
                        headers={**HEADERS, "Content-Security-Policy":
                                 "default-src 'none'; script-src 'self' https://telegram.org; "
                                 "style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; form-action 'none'; "
                                 "img-src 'self' https://*.telesco.pe https://*.telegram-cdn.org; "
                                 "media-src https://*.telesco.pe https://*.telegram-cdn.org"})


async def script(request):
    return FileResponse(Path(__file__).with_name("miniapp.js"), media_type="application/javascript", headers=HEADERS)


async def mascot(request):
    return FileResponse(Path(__file__).with_name("jarvis.webp"), media_type="image/webp",
                        headers={**HEADERS, "Cache-Control": "public, max-age=86400"})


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


class StaleCard(Exception):
    pass


def _change_partner(c, chat, payload):
    if not isinstance(payload, dict):
        raise ValueError
    action = payload.get("action")
    if action not in ("new", "edit", "done", "later", "schedule", "delete"):
        raise ValueError
    if action in ("new", "edit"):
        stage = payload["stage"]
        if type(stage) is not int or stage not in range(len(crm.STAGES)):
            raise ValueError
        if not all(isinstance(payload[k], str) for k in ("tg", "ig")):
            raise ValueError
        name = crm.parse_handle(payload["tg"].strip(), "tg", True)
        ig = crm.parse_handle(payload["ig"].strip(), "ig", True)
        if not name or not ig:
            raise ValueError
        if action == "new":
            return crm.insert(c, chat, name, ig, stage)
    for k in ("id", "rev"):
        if type(payload[k]) is not int or not 0 < payload[k] < 2**53:
            raise ValueError
    ident = (chat, payload["id"], payload["rev"])
    where = " WHERE owner=? AND id=? AND rev=?"
    row = c.execute("SELECT * FROM crm_contacts" + where, ident).fetchone()
    if not row:
        raise StaleCard
    if action == "delete":
        c.execute("DELETE FROM crm_contacts" + where, ident)
        return None
    if action == "edit":
        if stage == row["stage"]:
            c.execute("UPDATE crm_contacts SET tg=?,ig=?,rev=rev+1" + where, (name, ig, *ident))
            return row["id"]
        due, task = crm.defaults(stage)
    else:
        name, ig, stage = row["tg"], row["ig"], row["stage"]
        if action == "schedule":
            task = payload["task"]
            if type(task) is not int or task not in range(len(crm.ACTIONS)):
                raise ValueError
            when = dt.datetime.strptime(payload["when"], "%Y-%m-%dT%H:%M").replace(tzinfo=crm.ZONE)
            if when <= crm.now():
                raise ValueError
            due = int(when.timestamp())
        elif action == "later" and row["due"]:
            due, task = crm.stamp(crm.now().date() + dt.timedelta(days=1)), row["task"]
        elif action == "done" and row["due"]:
            due, task = None, None
        else:
            raise ValueError
    c.execute("""UPDATE crm_contacts SET tg=?,ig=?,stage=?,due=?,task=?,
                 notified=0,lease=0,rev=rev+1""" + where, (name, ig, stage, due, task, *ident))
    return row["id"]


def _partners(chat, body):
    with crm.database() as c:
        changed = None
        if body:
            c.execute("BEGIN IMMEDIATE")
            changed = _change_partner(c, chat, json.loads(body))
        rows = c.execute("""SELECT id,rev,tg,ig,stage,due,task FROM crm_contacts
                             WHERE owner=? ORDER BY id DESC""", (chat,))
        today = crm.now().date()
        return {"items": [dict(row) for row in rows], "changed": changed,
                "today": crm.stamp(today, 0), "tomorrow": crm.stamp(today + dt.timedelta(days=1), 0),
                "stages": crm.STAGES, "actions": crm.ACTIONS}


async def partners(request):
    raw = request.headers.get("X-Telegram-Init-Data", "")
    chat = await run_in_threadpool(_workspace, raw)
    if not chat:
        return JSONResponse({"error": "forbidden"}, status_code=403, headers=HEADERS)
    try:
        body = bytearray()
        async for part in request.stream():
            if len(body) + len(part) > 2048:
                raise ValueError
            body.extend(part)
        return JSONResponse(await run_in_threadpool(_partners, chat, body), headers=HEADERS)
    except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
        return JSONResponse({"error": "invalid"}, status_code=400, headers=HEADERS)
    except StaleCard:
        return JSONResponse({"error": "stale"}, status_code=409, headers=HEADERS)
    except sqlite3.IntegrityError:
        return JSONResponse({"error": "duplicate"}, status_code=409, headers=HEADERS)


def _overview(chat):
    from . import trends
    current = crm.now()
    day = crm.stamp(current.date(), 0)
    end = crm.stamp(current.date() + dt.timedelta(days=1), 0)
    with crm.database() as c:
        trends.setup(c)
        c.execute("BEGIN")
        contacts, scheduled, overdue, today = c.execute(
            """SELECT COUNT(*),COUNT(due),COUNT(CASE WHEN due<? THEN 1 END),
               COUNT(CASE WHEN due>=? AND due<? THEN 1 END)
               FROM crm_contacts WHERE owner=?""", (day, day, end, chat)).fetchone()
        agenda = [dict(row) for row in c.execute(
            """SELECT id,rev,tg,ig,stage,due,task FROM crm_contacts
               WHERE owner=? AND due IS NOT NULL ORDER BY due,id LIMIT 4""", (chat,))]
        pins = c.execute("SELECT COUNT(*) FROM posts WHERE status='posted' AND created_at>=?",
                         (day,)).fetchone()[0]
        clips, saved = c.execute("""SELECT COUNT(DISTINCT cluster),
            COUNT(DISTINCT CASE WHEN saved=1 THEN cluster END) FROM clips""").fetchone()
    return dict(contacts=contacts, overdue=overdue, today=today, pins=pins, scheduled=scheduled,
                agenda=agenda, tomorrow=end, stages=crm.STAGES, actions=crm.ACTIONS,
                clips=clips, saved=saved, mode=telegram_bot._mode(), day=day)


async def overview(request):
    chat = await run_in_threadpool(_workspace, request.headers.get("X-Telegram-Init-Data", ""))
    if not chat:
        return JSONResponse({"error": "forbidden"}, status_code=403, headers=HEADERS)
    return JSONResponse(await run_in_threadpool(_overview, chat), headers=HEADERS)
