"""Pinterest counters for cohorts of published photo pins. None means unavailable."""
import csv
import datetime as dt
import io
import json
import threading
import time
import zoneinfo

from . import composio_publisher as cp
from . import db
from .settings import load_config

FIELDS = {"impression": "impressions", "save": "saves", "pin_click": "clicks", "outbound_click": "outbound"}
COUNTERS = tuple(FIELDS.values())
_refreshing = threading.Lock()


def _metrics(pin: dict, fields=FIELDS) -> dict:
    # Composio wraps Pinterest metrics in nested time windows. Don't sum overlapping periods.
    out = dict.fromkeys(fields.values())

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                field = fields.get(key.lower())
                if field and type(value) in (str, int, float):
                    if isinstance(value, str) and not value.isdecimal():
                        continue
                    if 0 <= float(value) < 2**63:
                        out[field] = max(out[field] or 0, int(value))
                elif isinstance(value, (dict, list)):
                    walk(value)
        elif isinstance(node, list):
            for entry in node:
                walk(entry)

    walk(pin.get("pin_metrics"))
    return out


def _tables(c):
    c.execute("CREATE TABLE IF NOT EXISTS metrics(pin_id TEXT PRIMARY KEY, impressions INT, saves INT, "
              "clicks INT, outbound INT, updated_at REAL)")
    # Before this release a missing metric was written as zero. Don't trust those zeros.
    c.execute("CREATE TABLE IF NOT EXISTS metric_sources(pin_id TEXT PRIMARY KEY, verified REAL)")


def _pages(acc, board=None):
    args = {"page_size": 250, "include_metrics": True}
    if board:
        args["board_id"] = board
    seen = set()
    for _ in range(20):
        data = cp._run(acc, "PINTEREST_LIST_PINS", args.copy())
        pins = cp._items(data)
        yield from pins
        cursor = None
        while isinstance(data, dict):
            cursor = data.get("bookmark") or data.get("next_cursor")
            if cursor:
                break
            data = data.get("response_data") or data.get("data")
        if not pins or not cursor or cursor in seen:
            break
        seen.add(cursor)
        args["bookmark"] = cursor


def _account(acc):
    from . import video_stats
    with db.conn() as c:
        targets = {str(r[0]): r[1] for r in c.execute(
            "SELECT pin_id,board FROM posts WHERE account_id=? AND status='posted' AND pin_id IS NOT NULL",
            (acc["id"],))}
        videos = video_stats.targets(c,acc)
    all_targets={**targets,**{pid:meta[1] for pid,meta in videos.items()}}
    found, films = {}, {}

    def collect(board=None):
        for p in _pages(acc, board):
            pid = str(p.get("id"))
            if pid not in all_targets:
                continue
            if pid in targets:
                values=_metrics(p)
                if any(v is not None for v in values.values()):
                    found[pid]=values
            if pid in videos:
                values=_metrics(p,video_stats.FIELDS)
                if any(v is not None for v in values.values()):
                    prev=films.setdefault(pid,dict.fromkeys(video_stats.KEYS))
                    prev.update({k:v for k,v in values.items() if v is not None})
            if len(found)==len(targets) and len(films)==len(videos):
                break

    if all_targets:
        try:
            collect()  # No board_id requests all visible pins owned by this profile.
        except cp.ComposioError:
            if not any(all_targets.values()):
                raise
        # Some boards are omitted from the profile listing. Only look up cached board IDs.
        # cp.board_id can create boards and must never be used by analytics.
        missing = {board for pid, board in all_targets.items() if pid not in found and pid not in films and board}
        for name in sorted(missing)[:20]:
            board = db.get_state(f"board_id:{acc['id']}:{name}")
            if board:
                try:
                    collect(board)
                except cp.ComposioError:
                    # An inaccessible board must not discard the rest of the profile.
                    continue
    now = time.time()
    with db.conn() as c:
        video_stats.store(c,acc["id"],videos,films,now)
        for pid, values in found.items():
            # Clear legacy placeholders once, retaining legitimate zeros on later partial responses.
            c.execute("""UPDATE metrics SET impressions=NULLIF(impressions,0),saves=NULLIF(saves,0),
                         clicks=NULLIF(clicks,0),outbound=NULLIF(outbound,0)
                         WHERE pin_id=? AND NOT EXISTS (SELECT 1 FROM metric_sources WHERE pin_id=?)""",(pid,pid))
            c.execute("""INSERT INTO metrics(pin_id,impressions,saves,clicks,outbound,updated_at)
                         VALUES(?,?,?,?,?,?) ON CONFLICT(pin_id) DO UPDATE SET
                         impressions=COALESCE(excluded.impressions,metrics.impressions),
                         saves=COALESCE(excluded.saves,metrics.saves),
                         clicks=COALESCE(excluded.clicks,metrics.clicks),
                         outbound=COALESCE(excluded.outbound,metrics.outbound),
                         updated_at=excluded.updated_at""",
                      (pid, *(values[k] for k in COUNTERS), now))
            c.execute("INSERT OR REPLACE INTO metric_sources VALUES(?, ?)", (pid, now))
    return ({"received": len(found), "published": len(targets)},
            {"received": len(films), "published": len(videos)})


def refresh() -> int:
    if not _refreshing.acquire(blocking=False):
        raise RuntimeError("Обновление статистики уже выполняется")
    try:
        with db.conn() as c:
            _tables(c)
        report, film_report = {}, {}
        for acc in load_config()["accounts"]:
            if acc.get("composio_account"):
                try:
                    report[acc["id"]], film_report[acc["id"]] = _account(acc)
                except Exception as exc:
                    report[acc["id"]] = film_report[acc["id"]] = {"error": type(exc).__name__}
        db.set_state("metrics_report", json.dumps(report))
        db.set_state("video_metrics_report", json.dumps(film_report))
        if any("error" in row or (row["published"] and not row["received"]) for row in report.values()):
            db.set_state("stats_error", "Нет ответа с метриками для части аккаунтов")
            raise RuntimeError("Нет ответа с метриками для части аккаунтов")
        db.set_state("stats_error", "")
        db.set_state("stats_updated", time.time())
        return sum(row["received"] for row in (*report.values(),*film_report.values()))
    finally:
        _refreshing.release()


def rows(days: int | None = None) -> list[dict]:
    tz = zoneinfo.ZoneInfo(load_config().get("timezone", "UTC"))
    since = 0
    if days:
        today = dt.datetime.now(tz).date()
        since = dt.datetime.combine(today - dt.timedelta(days=days-1), dt.time(), tz).timestamp()
    with db.conn() as c:
        _tables(c)
        res = c.execute("""SELECT p.created_at, p.account_id, p.pin_id, p.title, ph.post_id,
                COALESCE(NULLIF(p.variant,''),'prompt') variant, COALESCE(NULLIF(p.board,''),'') board,
                COALESCE(NULLIF(p.format,''),'9:16') format,
                m.impressions, m.saves, m.clicks, m.outbound, src.verified
            FROM posts p LEFT JOIN photos ph ON ph.id=p.photo_id LEFT JOIN metrics m ON m.pin_id=p.pin_id
            LEFT JOIN metric_sources src ON src.pin_id=p.pin_id
            WHERE p.status='posted' AND p.created_at>=? ORDER BY p.created_at DESC""", (since,)).fetchall()
    out = []
    for r in res:
        d = dict(r)
        if not d.pop("verified"):
            for k in COUNTERS:
                if d[k] == 0:
                    d[k] = None
        d["time"] = dt.datetime.fromtimestamp(d.pop("created_at"), tz).strftime("%Y-%m-%d %H:%M")
        d["url"] = f"https://www.pinterest.com/pin/{d['pin_id']}/" if str(d["pin_id"]).isdigit() else ""
        out.append(d)
    return out


def summarize(pins):
    totals = {"pins": len(pins), "measured": sum(p["impressions"] is not None for p in pins)}
    for k in COUNTERS:
        values = [p[k] for p in pins if p[k] is not None]
        totals[k] = sum(values) if values else None
    paired = [p for p in pins if p["outbound"] is not None and p["impressions"] is not None]
    base = sum(p["impressions"] for p in paired)
    totals["ctr"] = round(100 * sum(p["outbound"] for p in paired) / base, 2) if base else None
    return totals


def fmt(value, suffix=""):
    return "—" if value is None else f"{value:,}".replace(",", " ") + suffix


def daily(days: int = 14) -> list[dict]:
    groups = {}
    for p in rows(days):
        groups.setdefault(p["time"][:10], []).append(p)
    return [dict(day=key, **summarize(group)) for key, group in groups.items()]


def by(field: str, days: int = 14) -> list[dict]:
    groups = {}
    for p in rows(days):
        groups.setdefault(p[field] or "—", []).append(p)
    return sorted([dict(name=k, **summarize(v)) for k, v in groups.items()], key=lambda g: -g["pins"])


def report():
    pins = rows(7)
    return {"last_fetch": json.loads(db.get_state("metrics_report") or "{}"),
            "published_7d": summarize(pins),
            "accounts_7d": {a: summarize([p for p in pins if p["account_id"] == a])
                            for a in sorted({p["account_id"] for p in pins})}}


def csv_text() -> str:
    buf = io.StringIO()
    cols = ["time", "account_id", "variant", "format", "board", "title", "url", "impressions", "saves", "clicks",
            "outbound", "post_id"]
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore", delimiter=";")
    w.writeheader()
    w.writerows(rows())
    return "\ufeff" + buf.getvalue()  # BOM so Excel opens Cyrillic correctly
