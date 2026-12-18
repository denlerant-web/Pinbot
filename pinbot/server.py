"""MCP connector for Claude + OAuth pages for connecting Pinterest accounts + the scheduler.

Run:  python -m pinbot.server
Connector URL for Claude:  {PUBLIC_BASE_URL}/{ADMIN_SECRET}/mcp
"""
import contextlib
import hmac
import logging
import secrets

import uvicorn
from mcp.server.mcpserver import MCPServer
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, RedirectResponse

from . import db, pinterest, scheduler
from .pipeline import collect_all, run_once
from .settings import api_base, dry_run, env, load_config

logging.basicConfig(level=logging.INFO)
SECRET = env("ADMIN_SECRET")
if len(SECRET) < 24:
    raise SystemExit("Задайте ADMIN_SECRET в .env (минимум 24 символа: openssl rand -hex 24)")

mcp = MCPServer("pinterest-autoposter", instructions=(
    "Tools for Denis's Pinterest autoposting. Posting is automatic on schedule. "
    "Use preview_pin before post_now. Never post to real accounts unless the user asked."))
_oauth_states: dict[str, str] = {}


def _accounts() -> list[str]:
    return [a["id"] for a in load_config()["accounts"]]


@mcp.tool()
def status() -> dict:
    """Overall state: mode, accounts and whether they are connected, today's posts, last errors."""
    with db.conn() as c:
        recent = [dict(r) for r in c.execute(
            "SELECT account_id,status,title,pin_id,error,datetime(created_at,'unixepoch') AS at "
            "FROM posts ORDER BY id DESC LIMIT 15")]
        photos = c.execute("SELECT COUNT(*) FROM photos").fetchone()[0]
    accs = []
    for acc in load_config()["accounts"]:
        a = acc["id"]
        if acc.get("composio_account"):
            accs.append({"id": a, "publisher": "composio", "composio_account": acc["composio_account"],
                         "check": "call check_pinterest"})
            continue
        t = db.get_tokens(a)
        accs.append({"id": a, "publisher": "pinterest_api", "connected": bool(t),
                     "username": t["username"] if t else None})
    from .settings import ROOT
    try:
        head = (ROOT / ".git/HEAD").read_text().strip()
        version = (ROOT / ".git" / head[5:]).read_text().strip()[:7] if head.startswith("ref:") else head[:7]
    except OSError:
        version = "?"
    key = env("COMPOSIO_API_KEY").strip()
    return {"version": version, "composio_key": (key[:3] + "…") if key else "missing",
            "dry_run": dry_run(), "paused": db.get_state("paused") == "1",
            "photos_collected": photos, "accounts": accs, "recent_posts": recent}


@mcp.tool()
def connect_link(account_id: str) -> str:
    """Link that Denis opens in his browser to connect a Pinterest account (logs in on pinterest.com)."""
    if account_id not in _accounts():
        return f"Неизвестный аккаунт. Есть: {_accounts()}"
    if env("COMPOSIO_API_KEY"):
        from . import composio_publisher
        return composio_publisher.connect_link(account_id)
    return f'{env("PUBLIC_BASE_URL").rstrip("/")}/oauth/start?account={account_id}&key={SECRET}'


@mcp.tool()
def check_pinterest(account_id: str) -> dict:
    """Read-only check of an account's Composio connection: connection id and its boards."""
    from . import composio_publisher as cp
    from .pipeline import account
    acc = account(load_config(), account_id)
    ca_id, user_id = ("composio-connect", "") if env("COMPOSIO_API_KEY").startswith("ck_") else cp.resolve(acc)
    boards = cp._items(cp._run(acc, "PINTEREST_LIST_BOARDS", {"page_size": 250}))
    return {"connected_account_id": ca_id, "user_id": user_id,
            "boards": [b.get("name") for b in boards], "target_board": acc["board"]}


@mcp.tool()
def collect_photos() -> str:
    """Fetch new photos from the Telegram channels in config.yaml now."""
    return f"Новых фото: {collect_all()}"


@mcp.tool()
def list_boards(account_id: str) -> list[dict]:
    """Boards of a connected account."""
    return [{"id": b["id"], "name": b["name"], "pins": b.get("pin_count")}
            for b in pinterest.Client(account_id).boards()]


@mcp.tool()
def create_board(account_id: str, name: str, description: str = "") -> dict:
    """Create a board on a connected account."""
    return pinterest.Client(account_id).create_board(name, description)


@mcp.tool()
def preview_pin(account_id: str) -> dict:
    """Prepare the next pin for an account without publishing: texts and an image file on the server."""
    return run_once(account_id, force_dry=True)


@mcp.tool()
def post_now(account_id: str) -> dict:
    """Publish the next pin for an account right now (respects DRY_RUN and the daily limit)."""
    return run_once(account_id)


@mcp.tool()
def set_paused(paused: bool) -> str:
    """Pause or resume all scheduled posting."""
    db.set_state("paused", "1" if paused else "0")
    return "Пауза включена" if paused else "Постинг возобновлён"


def _dashboard_html() -> str:
    import datetime as dt
    import html
    import zoneinfo
    from .pipeline import daily_limit
    cfg = load_config()
    tz = zoneinfo.ZoneInfo(cfg.get("timezone", "UTC"))
    start = dt.datetime.now(tz).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    with db.conn() as c:
        rows = c.execute("SELECT p.*, ph.post_id FROM posts p LEFT JOIN photos ph ON ph.id=p.photo_id "
                         "WHERE p.status IN ('posted','error') ORDER BY p.id DESC LIMIT 40").fetchall()
        total_photos = c.execute("SELECT COUNT(*) FROM photos WHERE prompt!=''").fetchone()[0]
        cards = []
        for acc in cfg["accounts"]:
            posted = c.execute("SELECT COUNT(*) FROM posts WHERE account_id=? AND status='posted' AND created_at>=?",
                               (acc["id"], start)).fetchone()[0]
            errors = c.execute("SELECT COUNT(*) FROM posts WHERE account_id=? AND status='error' AND created_at>=?",
                               (acc["id"], dt.datetime.now(tz).timestamp() - 3600)).fetchone()[0]
            used = c.execute("SELECT COUNT(DISTINCT photo_id) FROM posts WHERE account_id=? AND status='posted'",
                             (acc["id"],)).fetchone()[0]
            cards.append(f"<div class=card><b>{html.escape(acc['id'])}</b><br>Сегодня: <b>{posted}</b> из "
                         f"{daily_limit(acc)} · ошибок за час: {errors}<br>Фото в запасе: {max(0, total_photos - used)}</div>")
    mode = "публикация включена" if not dry_run() else "тестовый режим"
    if db.get_state("paused") == "1":
        mode = "на паузе"
    items = []
    for r in rows:
        t = dt.datetime.fromtimestamp(r["created_at"], tz).strftime("%d.%m %H:%M")
        if r["status"] == "posted":
            link = f'<a href="https://www.pinterest.com/pin/{html.escape(str(r["pin_id"]))}/">{html.escape(r["title"] or "пин")}</a>'
            items.append(f"<li><span class=t>{t}</span> ✅ {link}</li>")
        else:
            items.append(f"<li><span class=t>{t}</span> ❌ {html.escape((r['error'] or '')[:160])}</li>")
    return f"""<!doctype html><html lang=ru><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><meta http-equiv=refresh content=30>
<title>Pinbot</title><style>body{{font:15px -apple-system,system-ui,sans-serif;margin:16px;color:#222}}
.card{{background:#f4f4f6;border-radius:12px;padding:12px;margin:8px 0}}li{{margin:8px 0;list-style:none}}
ul{{padding:0}}.t{{color:#888;font-size:13px;margin-right:6px}}a{{color:#c00}}</style></head><body>
<h2>Pinbot</h2><div>Режим: <b>{mode}</b> · обновляется каждые 30 секунд</div>{''.join(cards)}
<h3>Последние пины</h3><ul>{''.join(items) or '<li>Пока пусто</li>'}</ul></body></html>"""


@mcp.custom_route("/img/{name}", methods=["GET"])
async def image(request: Request):
    """Finished pin images, so Make/Pinterest can download them by URL."""
    from .pipeline import PUBLIC
    name = request.path_params["name"]
    path = PUBLIC / name
    if "/" in name or ".." in name or not path.is_file():
        return HTMLResponse("Not found", status_code=404)
    return FileResponse(path, media_type="image/jpeg")


@mcp.custom_route("/oauth/start", methods=["GET"])
async def oauth_start(request: Request):
    if not hmac.compare_digest(request.query_params.get("key", ""), SECRET):
        return HTMLResponse("Forbidden", status_code=403)
    acc = request.query_params.get("account", "")
    if acc not in _accounts():
        return HTMLResponse("Unknown account", status_code=404)
    state = secrets.token_urlsafe(24)
    _oauth_states[state] = acc
    return RedirectResponse(pinterest.authorize_url(state))


@mcp.custom_route("/oauth/callback", methods=["GET"])
async def oauth_callback(request: Request):
    acc = _oauth_states.pop(request.query_params.get("state", ""), None)
    code = request.query_params.get("code")
    if not acc or not code:
        return HTMLResponse("Ссылка устарела, откройте её заново.", status_code=400)
    tok = pinterest.exchange_code(code)
    db.save_tokens(acc, tok)
    try:
        name = pinterest.Client(acc).me().get("username", "")
        db.save_tokens(acc, tok, name)
    except Exception:
        name = "?"
    return HTMLResponse(f"<h2>Готово: {acc} подключён (Pinterest: {name}). Окно можно закрыть.</h2>")


@mcp.custom_route("/" + SECRET + "/dashboard", methods=["GET"])
async def dashboard(request: Request):
    """Live status page for Denis (the secret is part of the address)."""
    return HTMLResponse(_dashboard_html())


def main() -> None:
    app = mcp.streamable_http_app(streamable_http_path=f"/{SECRET}/mcp", host="0.0.0.0")
    sched = scheduler.build()
    inner = app.router.lifespan_context

    @contextlib.asynccontextmanager
    async def lifespan(a):
        sched.start()
        try:
            async with inner(a):
                yield
        finally:
            sched.shutdown(wait=False)

    app.router.lifespan_context = lifespan
    uvicorn.run(app, host="0.0.0.0", port=int(env("PORT", "8080")))


if __name__ == "__main__":
    main()
