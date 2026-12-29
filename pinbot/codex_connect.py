"""Owner-only device login for the isolated SOUL worker."""
from pathlib import Path
import re

from starlette.concurrency import run_in_threadpool
from starlette.responses import FileResponse, JSONResponse

from . import gemini, miniapp, soul_video

HEADERS = {**miniapp.HEADERS, "Content-Security-Policy":
           "default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; connect-src 'self'; "
           "base-uri 'none'; form-action 'none'; object-src 'none'; frame-ancestors 'none'"}


async def page(request):
    name = "codex.js" if request.url.path.endswith(".js") else "codex.html"
    return FileResponse(Path(__file__).with_name(name), headers=HEADERS)


async def settings(request):
    def reply(state, status=200, **extra):
        return JSONResponse({"state":state, **extra},status_code=status,headers=HEADERS)

    raw = request.headers.get("X-Telegram-Init-Data","")
    owner = await run_in_threadpool(gemini.primary, raw)
    if not owner:
        return reply("forbidden",403)
    # No URL, code, login credentials, subprocess or model arguments from clients.
    action = request.headers.get("X-Device-Action")
    if action not in ("start","status","cancel"):
        return reply("invalid",400)
    try:
        result = await run_in_threadpool(soul_video.rpc, {"device":action}, 32)
    except soul_video.Problem as exc:
        return reply("busy" if str(exc)=="busy" else "unavailable",503)
    except TimeoutError:
        return reply("unavailable",503,reason="timeout")
    except (OSError,ValueError):
        return reply("unavailable",503)
    state = result.get("state")
    reason = soul_video.device_reason(result)
    if reason and state in ("idle","unavailable"):
        return reply("unavailable",503,reason=reason)
    if state not in ("idle","pending","ready"):
        return reply("unavailable",503)
    if action=="start" and state=="pending" and "code" in result:
        if await run_in_threadpool(gemini.primary, raw) != owner:
            return reply("forbidden",403)
        code = result["code"]
        if not isinstance(code,str) or not re.fullmatch(r"[a-zA-Z0-9-]{6,24}",code):
            return reply("unavailable",503)
        return reply(state,code=code)
    return reply(state)

