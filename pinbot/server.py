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

from . import db, pinterest, scheduler, miniapp, trends, gemini, codex_connect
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


def _repin_status() -> dict:
    from . import repins
    with db.conn() as c:
        repins._table(c)
        pool = c.execute("SELECT COUNT(*) FROM repin_pool").fetchone()[0]
        last = [dict(r) for r in c.execute("SELECT account_id,pin_id,status,error,datetime(created_at,'unixepoch') at "
                                           "FROM repins ORDER BY id DESC LIMIT 5")]
        resolved = {r[0][15:]: r[1] for r in c.execute("SELECT key,value FROM state WHERE key LIKE 'repin_resolved:%'")}
    return {"pool": pool, "collect_error": db.get_state("repins_collect_error"), "resolved": resolved, "last": last}


def _video_status() -> dict:
    # Preserve attempt history in SQLite. A successful retry resolves the earlier error.
    with db.conn() as c:
        items = dict(c.execute("SELECT key,value FROM state WHERE key LIKE 'video_done:%' "
                               "OR key LIKE 'video_err:%' OR key LIKE 'video_try:%' ORDER BY key"))
    for key, value in list(items.items()):
        if key.startswith("video_done:") and value and value != "error":
            suffix = key.removeprefix("video_done:")
            items.pop("video_err:" + suffix, None)
            items.pop("video_try:" + suffix, None)
    return items


@mcp.tool()
def status() -> dict:
    """Overall state: mode, accounts and whether they are connected, today's posts, last errors."""
    from . import telegram_bot, stats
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
    from . import video_stats
    from .settings import ROOT
    try:
        head = (ROOT / ".git/HEAD").read_text().strip()
        version = (ROOT / ".git" / head[5:]).read_text().strip()[:7] if head.startswith("ref:") else head[:7]
    except OSError:
        version = "?"
    from . import composio_publisher as cpub
    return {"version": version, "composio_project_key": (cpub.project_key()[:3] + "…") if cpub.project_key() else "missing",
            "composio_connect_key": (cpub.connect_key()[:3] + "…") if cpub.connect_key() else "missing",
            "composio_route": db.get_state("composio_route"),
            "composio_project_error": db.get_state("composio_project_error"),
            "video_analytics": video_stats.report(),
            "pin_analytics": stats.report(), "stats_updated": db.get_state("stats_updated"), "stats_error": db.get_state("stats_error"),
            "telegram_bot": {"token": bool(env("TELEGRAM_BOT_TOKEN")), "owner_linked": bool(telegram_bot.owner()), "error": db.get_state("tg_error"), "bot": db.get_state("tg_me"), "last_message": db.get_state("tg_last_message"),
                             "claim_code_set": bool(env("TG_CLAIM_CODE")), **telegram_bot.diagnostics()},
            "repins": _repin_status(),
            "video_queue": {"error": db.get_state("video_queue_error"), "items": _video_status()},
            "videos": {"feed": trends.summary(), "channels": __import__("pinbot.videos", fromlist=["x"]).channels(),
                       "group": db.get_state("video_group_title") if db.get_state("video_group") else None,
                       "error": db.get_state("videos_error")},
            "dry_run": dry_run(), "paused": db.get_state("paused") == "1",
            "photos_collected": photos, "accounts": accs, "recent_posts": recent}


@mcp.tool()
def connect_link(account_id: str) -> str:
    """Link that Denis opens in his browser to connect a Pinterest account (logs in on pinterest.com)."""
    if account_id not in _accounts():
        return f"Неизвестный аккаунт. Есть: {_accounts()}"
    from . import composio_publisher
    if composio_publisher.project_key():
        return composio_publisher.connect_link(account_id)
    return f'{env("PUBLIC_BASE_URL").rstrip("/")}/oauth/start?account={account_id}&key={SECRET}'


@mcp.tool()
def check_pinterest(account_id: str) -> dict:
    """Read-only check of an account's Composio connection: connection id and its boards."""
    from . import composio_publisher as cp
    from .pipeline import account
    acc = account(load_config(), account_id)
    ca_id, user_id = cp.resolve(acc) if cp.project_key() else ("composio-connect", "")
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
    from .pipeline import account
    acc = account(load_config(), account_id)
    if acc.get("composio_account"):
        from . import composio_publisher as cp
        return [{"id": b.get("id"), "name": b.get("name"), "pins": b.get("pin_count")}
                for b in cp._items(cp._run(acc, "PINTEREST_LIST_BOARDS", {"page_size": 250}))]
    return [{"id": b["id"], "name": b["name"], "pins": b.get("pin_count")}
            for b in pinterest.Client(account_id).boards()]


@mcp.tool()
def create_board(account_id: str, name: str, description: str = "") -> dict:
    """Create a board on a connected account."""
    from .pipeline import account
    acc = account(load_config(), account_id)
    if acc.get("composio_account"):
        from . import composio_publisher as cp
        return cp._run(acc, "PINTEREST_CREATE_BOARD", {"name": name, "description": description})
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
    from . import stats
    from .pipeline import daily_limit
    cfg = load_config()
    tz = zoneinfo.ZoneInfo(cfg.get("timezone", "UTC"))
    now = dt.datetime.now(tz)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    with db.conn() as c:
        total_photos = c.execute("SELECT COUNT(*) FROM photos WHERE prompt!=''").fetchone()[0]
        errs = c.execute("SELECT created_at, error FROM posts WHERE status='error' AND created_at>=? "
                         "ORDER BY id DESC LIMIT 5", (now.timestamp() - 3600,)).fetchall()
        cards = []
        for acc in cfg["accounts"]:
            posted = c.execute("SELECT COUNT(*) FROM posts WHERE account_id=? AND status='posted' AND created_at>=?",
                               (acc["id"], start)).fetchone()[0]
            used = c.execute("SELECT COUNT(DISTINCT photo_id) FROM posts WHERE account_id=? AND status='posted'",
                             (acc["id"],)).fetchone()[0]
            cards.append(f"<div class=card><div class=k>{html.escape(acc['id'])} · сегодня</div>"
                         f"<div class=v>{posted}<small> / {daily_limit(acc)}</small></div>"
                         f"<div class=k>фото в запасе: {max(0, total_photos - used)}</div></div>")
    mode = "✅ публикация включена" if not dry_run() else "🧪 тестовый режим"
    if db.get_state("paused") == "1":
        mode = "⏸ на паузе"
    tot = stats.summarize(stats.rows(7))
    names = {"pins": "пинов", "impressions": "показов", "saves": "сохранений", "clicks": "кликов", "outbound": "переходов"}
    totals = "".join(f"<div class=card><div class=v>{stats.fmt(tot[k])}</div><div class=k>{names[k]}</div></div>"
                     .replace(",", " ") for k in names)
    days = stats.daily(14)
    mx = max([d["pins"] for d in days] + [1])
    mi = max([d["impressions"] or 0 for d in days] + [1])
    trs = "".join(
        f"<tr><td>{d['day'][8:]}.{d['day'][5:7]}</td>"
        f"<td><div class=bar style='width:{70 * d['pins'] // mx}px'></div>{d['pins']}</td>"
        f"<td><div class='bar b2' style='width:{70 * (d['impressions'] or 0) // mi}px'></div>{stats.fmt(d['impressions'])}</td>"
        f"<td>{stats.fmt(d['saves'])}</td><td>{stats.fmt(d['outbound'])}</td></tr>" for d in days)
    vnames = {"prompt": "Промпт на фото", "hook": "«Нейрофото» + кнопка",
              **{k: f"«{v[1]}»" for k, v in __import__("pinbot.overlay", fromlist=["HOOKS"]).HOOKS.items()}}
    def group_table(items, label):
        body = "".join(f"<tr><td style='white-space:normal'>{html.escape(vnames.get(g['name'], g['name']))}</td>"
                       f"<td>{g['pins']}</td><td>{stats.fmt(g['impressions'])}</td><td>{stats.fmt(g['outbound'])}</td>"
                       f"<td>{stats.fmt(g['ctr'], '%')}</td></tr>" for g in items)
        return (f"<table><tr><th>{label}</th><th>пинов</th><th>показов</th><th>переходов</th><th>CTR</th></tr>"
                f"{body or '<tr><td colspan=5>пока пусто</td></tr>'}</table>")
    ab_html = group_table(stats.by("variant"), "вариант")
    boards_html = group_table(stats.by("board"), "доска")
    format_html = group_table(stats.by("format"), "формат")
    pins = "".join(
        f"<li><span class=t>{r['time'][5:]}</span> <a href='{r['url']}' rel=noreferrer>{html.escape(r['title'] or 'пин')}</a>"
        f"<div class=m>👁 {stats.fmt(r['impressions'])} · Клики {stats.fmt(r['clicks'])} · 📌 {stats.fmt(r['saves'])} · 🔗 {stats.fmt(r['outbound'])}</div></li>"
        for r in stats.rows(3)[:40])
    err_html = "".join(f"<li>❌ {dt.datetime.fromtimestamp(e['created_at'], tz):%H:%M} "
                       f"{html.escape((e['error'] or '')[:160])}</li>" for e in errs)
    upd = db.get_state("stats_updated")
    upd = dt.datetime.fromtimestamp(float(upd), tz).strftime("%d.%m %H:%M") if upd else "ещё не обновлялась"
    return f"""<!doctype html><html lang=ru><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><meta http-equiv=refresh content=60>
<title>Pinbot</title><style>
body{{font:15px -apple-system,system-ui,sans-serif;margin:0;padding:16px;color:#1d1d1f;background:#fafafa}}
h2{{margin:0 0 4px}}h3{{margin:22px 0 8px}}.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(140px,1fr));gap:8px}}
.card{{background:#fff;border-radius:14px;padding:12px;box-shadow:0 1px 3px #0001}}.v{{font-size:26px;font-weight:600}}
.v small{{font-size:15px;color:#888}}.k{{color:#777;font-size:13px}}table{{border-collapse:collapse;width:100%;background:#fff;border-radius:14px}}
td,th{{white-space:nowrap;padding:7px 6px;text-align:left;font-size:14px;border-bottom:1px solid #eee}}th{{color:#888;font-weight:500}}
.bar{{display:inline-block;height:9px;background:#e60023;border-radius:5px;margin-right:6px;vertical-align:middle}}.b2{{background:#999}}
ul{{padding:0;margin:0}}li{{list-style:none;background:#fff;border-radius:12px;padding:10px;margin:6px 0}}
.t{{color:#888;font-size:13px}}.m{{color:#666;font-size:13px;margin-top:3px}}a{{color:#e60023;text-decoration:none}}
.btn{{display:inline-block;background:#e60023;color:#fff;padding:10px 14px;border-radius:12px;margin-top:8px}}
</style></head><body>
<h2>Pinbot</h2><div class=k>{mode} · {now:%d.%m %H:%M} · страница обновляется каждую минуту</div>
<div class=grid style="margin-top:12px">{''.join(cards)}</div>
<h3>Пины за последние 7 дней</h3><div class=k>Показы получены для {tot['measured']} из {tot['pins']}. Прочерк — нет данных. Показатели накопительные.</div><div class=grid>{totals}</div>
<div class=k style="margin-top:6px">Статистика обновляется раз в час, последний раз: {upd}. Pinterest считает показы с задержкой до суток.</div>
<a class=btn href="export.csv">⬇️ Выгрузить всё в Excel (CSV)</a>
<h3>A/B-тест оформления (14 дней)</h3>{ab_html}
<div class=k style="margin-top:4px">CTR — доля показов, после которых нажали «Перейти».</div>
<h3>A/B-тест формата: 9:16 или 2:3 (14 дней)</h3>{format_html}
<h3>По доскам (14 дней)</h3>{boards_html}
<h3>По дням</h3><table><tr><th>день</th><th>пинов</th><th>показов</th><th>сохр.</th><th>переходов</th></tr>{trs or '<tr><td colspan=5>пока пусто</td></tr>'}</table>
{('<h3>Ошибки за час</h3><ul>' + err_html + '</ul>') if err_html else ''}
<h3>Последние пины</h3><ul>{pins or '<li>пока пусто</li>'}</ul>
</body></html>"""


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


for path in ("/", "/mini", "/mini/"):
    mcp.custom_route(path, methods=["GET"])(miniapp.page)
mcp.custom_route("/mini/gemini", methods=["GET"])(gemini.page)
mcp.custom_route("/mini/gemini.js", methods=["GET"])(gemini.page)
mcp.custom_route("/mini/gemini", methods=["POST"])(gemini.settings)
mcp.custom_route("/mini/codex", methods=["GET"])(codex_connect.page)
mcp.custom_route("/mini/codex.js", methods=["GET"])(codex_connect.page)
mcp.custom_route("/mini/codex", methods=["POST"])(codex_connect.settings)
mcp.custom_route("/mini/partners", methods=["POST"])(miniapp.partners)
mcp.custom_route("/mini/overview", methods=["POST"])(miniapp.overview)
mcp.custom_route("/mini/app.js", methods=["GET"])(miniapp.script)
mcp.custom_route("/mini/jarvis.webp", methods=["GET"])(miniapp.mascot)
mcp.custom_route("/mini/data", methods=["POST"])(miniapp.data)
mcp.custom_route("/mini/trends", methods=["POST"])(miniapp.feed)


@mcp.custom_route("/" + SECRET + "/dashboard", methods=["GET"])
async def dashboard(request: Request):
    """Live status page for Denis (the secret is part of the address)."""
    return HTMLResponse(_dashboard_html(), headers=miniapp.HEADERS)


@mcp.custom_route("/" + SECRET + "/export.csv", methods=["GET"])
async def export_csv(request: Request):
    from starlette.responses import Response
    from . import stats
    return Response(stats.csv_text(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": "attachment; filename=pinbot-stats.csv"})


@mcp.tool()
def refresh_stats() -> str:
    """Pull the latest pin statistics from Pinterest now."""
    from . import stats
    return f"Обновлено пинов: {stats.refresh()}"


def main() -> None:
    app = mcp.streamable_http_app(streamable_http_path=f"/{SECRET}/mcp", host="0.0.0.0")
    sched = scheduler.build()
    inner = app.router.lifespan_context

    @contextlib.asynccontextmanager
    async def lifespan(a):
        sched.start()
        from . import telegram_bot
        telegram_bot.start()
        try:
            async with inner(a):
                yield
        finally:
            sched.shutdown(wait=False)

    app.router.lifespan_context = lifespan
    uvicorn.run(app, host="0.0.0.0", port=int(env("PORT", "8080")))


if __name__ == "__main__":
    main()
