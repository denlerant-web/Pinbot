"""Pin statistics from Pinterest (via Composio): impressions, saves, clicks. Refreshed hourly."""
import csv
import datetime as dt
import io
import time
import zoneinfo

from . import composio_publisher as cp
from . import db
from .settings import load_config

FIELDS = {"impression": "impressions", "save": "saves", "pin_click": "clicks", "outbound_click": "outbound"}


def _metrics(pin: dict) -> dict:
    """Pinterest returns pin_metrics like {"lifetime_metrics": {...}, "90d": {...}}; take the largest values."""
    out = {v: 0 for v in FIELDS.values()}
    def walk(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if k in FIELDS and isinstance(v, (int, float)):
                    out[FIELDS[k]] = max(out[FIELDS[k]], int(v))
                else:
                    walk(v)
    walk(pin.get("pin_metrics") or {})
    return out


def refresh() -> int:
    cfg = load_config()
    n = 0
    with db.conn() as c:
        c.execute("CREATE TABLE IF NOT EXISTS metrics(pin_id TEXT PRIMARY KEY, impressions INT, saves INT, "
                  "clicks INT, outbound INT, updated_at REAL)")
    for acc in cfg["accounts"]:
        if not acc.get("composio_account"):
            continue
        board = cp.board_id(acc)
        bookmark = None
        for _ in range(20):
            args = {"board_id": board, "page_size": 250, "include_metrics": True}
            if bookmark:
                args["bookmark"] = bookmark
            data = cp._run(acc, "PINTEREST_LIST_PINS", args)
            items = cp._items(data)
            with db.conn() as c:
                for p in items:
                    m = _metrics(p)
                    c.execute("INSERT OR REPLACE INTO metrics VALUES(?,?,?,?,?,?)",
                              (str(p["id"]), m["impressions"], m["saves"], m["clicks"], m["outbound"], time.time()))
                    n += 1
            bookmark = (data.get("bookmark") or data.get("next_cursor")
                        or (data.get("response_data") or {}).get("bookmark"))
            if not bookmark or not items:
                break
    db.set_state("stats_updated", str(time.time()))
    return n


def rows(days: int | None = None) -> list[dict]:
    """All published pins with their latest statistics, newest first."""
    tz = zoneinfo.ZoneInfo(load_config().get("timezone", "UTC"))
    with db.conn() as c:
        c.execute("CREATE TABLE IF NOT EXISTS metrics(pin_id TEXT PRIMARY KEY, impressions INT, saves INT, "
                  "clicks INT, outbound INT, updated_at REAL)")
        since = time.time() - days * 86400 if days else 0
        res = c.execute("""SELECT p.created_at, p.account_id, p.pin_id, p.title, ph.post_id,
                COALESCE(NULLIF(p.variant,''),'prompt') variant, COALESCE(NULLIF(p.board,''),'') board,
                COALESCE(NULLIF(p.format,''),'9:16') format,
                COALESCE(m.impressions,0) impressions, COALESCE(m.saves,0) saves,
                COALESCE(m.clicks,0) clicks, COALESCE(m.outbound,0) outbound
            FROM posts p LEFT JOIN photos ph ON ph.id=p.photo_id LEFT JOIN metrics m ON m.pin_id=p.pin_id
            WHERE p.status='posted' AND p.account_id NOT LIKE 'tg:%' AND p.created_at>=? ORDER BY p.created_at DESC""", (since,)).fetchall()
    out = []
    for r in res:
        d = dict(r)
        d["time"] = dt.datetime.fromtimestamp(d.pop("created_at"), tz).strftime("%Y-%m-%d %H:%M")
        d["url"] = f"https://www.pinterest.com/pin/{d['pin_id']}/"
        out.append(d)
    return out


def daily(days: int = 14) -> list[dict]:
    agg: dict[str, dict] = {}
    for r in rows(days):
        day = r["time"][:10]
        a = agg.setdefault(day, {"day": day, "pins": 0, "impressions": 0, "saves": 0, "clicks": 0, "outbound": 0})
        a["pins"] += 1
        for k in ("impressions", "saves", "clicks", "outbound"):
            a[k] += r[k]
    return sorted(agg.values(), key=lambda a: a["day"], reverse=True)


def csv_text() -> str:
    buf = io.StringIO()
    cols = ["time", "account_id", "variant", "format", "board", "title", "url", "impressions", "saves", "clicks",
            "outbound", "post_id"]
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore", delimiter=";")
    w.writeheader()
    w.writerows(rows())
    return "\ufeff" + buf.getvalue()  # BOM so Excel opens Cyrillic correctly


def by(field: str, days: int = 14) -> list[dict]:
    """Totals grouped by `variant`, `format` or `board`, with click-through to the link (outbound / impressions)."""
    agg: dict[str, dict] = {}
    for r in rows(days):
        key = r[field] or "—"
        a = agg.setdefault(key, {"name": key, "pins": 0, "impressions": 0, "saves": 0, "outbound": 0})
        a["pins"] += 1
        for k in ("impressions", "saves", "outbound"):
            a[k] += r[k]
    for a in agg.values():
        a["ctr"] = round(100 * a["outbound"] / a["impressions"], 2) if a["impressions"] else 0.0
        a["per_pin"] = round(a["outbound"] / a["pins"], 2) if a["pins"] else 0.0
    return sorted(agg.values(), key=lambda a: -a["pins"])
