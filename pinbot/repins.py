"""Saving other people's pins to the account's own board (repins), so accounts look like real users.

Where the pins come from:
  * public Pinterest RSS feeds of accounts/boards in `repins.sources` (e.g. "someuser" or "someuser/someboard");
  * pins of Denis's other accounts (cross_save), which also gives his own pins more saves.
Saving goes through Composio PINTEREST_SAVE_PIN (Pinterest v5 POST /pins/{id}/save).
"""
import datetime as dt
import logging
import random
import re
import time

import httpx

from . import db

log = logging.getLogger("pinbot.repins")
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131 Safari/537.36"}


def _table(c) -> None:
    c.execute("CREATE TABLE IF NOT EXISTS repin_pool(pin_id TEXT PRIMARY KEY, source TEXT, seen_at REAL)")
    c.execute("CREATE TABLE IF NOT EXISTS repins(id INTEGER PRIMARY KEY, account_id TEXT, pin_id TEXT, status TEXT, "
              "error TEXT, created_at REAL, UNIQUE(account_id, pin_id))")


def feed_url(source: str) -> str:
    s = source.strip().strip("/")
    s = re.sub(r"^https?://([a-z]+\.)?pinterest\.[a-z.]+/", "", s)
    return f"https://www.pinterest.com/{s}.rss" if "/" in s else f"https://www.pinterest.com/{s}/feed.rss"


def parse_feed(xml: str) -> list[str]:
    return list(dict.fromkeys(re.findall(r"pinterest\.[a-z.]+/pin/(\d{6,})", xml)))


def collect(cfg: dict) -> int:
    """Refresh the pool of pins to save from the RSS feeds."""
    sources = (cfg.get("repins") or {}).get("sources", [])
    added, errors = 0, []
    with httpx.Client(headers=UA, timeout=30, follow_redirects=True) as http, db.conn() as c:
        _table(c)
        for src in sources:
            try:
                if "pin.it/" in src:  # short share link: find out what it points to
                    target = str(http.get(src if src.startswith("http") else "https://" + src).url)
                    m = re.search(r"/pin/(\d{6,})", target)
                    if m:  # an example pin: save it, and take similar pins from its board and its author
                        added += c.execute("INSERT OR IGNORE INTO repin_pool VALUES(?,?,?)",
                                           (m.group(1), src, time.time())).rowcount
                        feeds = related_sources(http, m.group(1))
                        db.set_state(f"repin_resolved:{src}", ", ".join(feeds) or f"pin {m.group(1)} (no board found)")
                        for f in feeds:
                            for pid in parse_feed(http.get(feed_url(f)).text):
                                added += c.execute("INSERT OR IGNORE INTO repin_pool VALUES(?,?,?)",
                                                   (pid, src, time.time())).rowcount
                        continue
                    src_path = re.sub(r"^https?://[^/]+/", "", target).split("?")[0].strip("/")
                    src_path = re.sub(r"/_?(created|saved|pins)$", "", src_path)
                    db.set_state(f"repin_resolved:{src}", src_path)
                else:
                    src_path = src
                r = http.get(feed_url(src_path))
                r.raise_for_status()
                for pid in parse_feed(r.text):
                    added += c.execute("INSERT OR IGNORE INTO repin_pool VALUES(?,?,?)",
                                       (pid, src, time.time())).rowcount
            except Exception as e:
                errors.append(f"{src}: {str(e)[:80]}")
    db.set_state("repins_collect_error", "; ".join(errors)[:300])
    return added


def related_sources(http: httpx.Client, pin_id: str) -> list[str]:
    """Board and author of a public pin, read from its page: their feeds hold similar pins."""
    html = http.get(f"https://www.pinterest.com/pin/{pin_id}/").text
    found = []
    m = re.search(r'"board":\{[^{}]*?"url":"/([^"/]+/[^"/]+)/"', html)
    if m:
        found.append(m.group(1))
    m = re.search(r'"pinner":\{[^{}]*?"username":"([^"]+)"', html) or re.search(
        r'"native_creator":\{[^{}]*?"username":"([^"]+)"', html)
    if m:
        found.append(m.group(1))
    return list(dict.fromkeys(found))


def _saved_today(c, account_id: str) -> int:
    start = dt.datetime.combine(dt.date.today(), dt.time()).timestamp()
    return c.execute("SELECT COUNT(*) FROM repins WHERE account_id=? AND status='saved' AND created_at>=?",
                     (account_id, start)).fetchone()[0]


def _candidate(c, acc: dict, accounts: list[dict], cross: bool) -> str | None:
    done = "SELECT pin_id FROM repins WHERE account_id=?"
    own = "SELECT pin_id FROM posts WHERE account_id=? AND pin_id IS NOT NULL"
    pool = [r[0] for r in c.execute(f"SELECT pin_id FROM repin_pool WHERE pin_id NOT IN ({done}) "
                                    f"AND pin_id NOT IN ({own}) ORDER BY seen_at DESC LIMIT 200",
                                    (acc["id"], acc["id"]))]
    if cross and len(accounts) > 1:
        others = [a["id"] for a in accounts if a["id"] != acc["id"]]
        marks = ",".join("?" * len(others))
        pool += [r[0] for r in c.execute(
            f"SELECT pin_id FROM posts WHERE status='posted' AND pin_id IS NOT NULL AND account_id IN ({marks}) "
            f"AND created_at < ? AND pin_id NOT IN ({done}) ORDER BY id DESC LIMIT 100",
            (*others, time.time() - 3600, acc["id"]))]
    return random.choice(pool) if pool else None


def is_due(acc: dict, per_day: int, now: dt.datetime) -> bool:
    a, b = [dt.datetime.combine(now.date(), dt.time.fromisoformat(x), now.tzinfo) for x in acc["window"]]
    if not a <= now <= b or per_day <= 0:
        return False
    with db.conn() as c:
        _table(c)
        done = _saved_today(c, acc["id"])
    return done < per_day * (now - a) / (b - a) + 1 and random.random() < 0.7


def save_one(acc: dict, cfg: dict) -> dict:
    """Save one pin from the pool to this account's repin board."""
    from . import composio_publisher as cp
    rcfg = cfg.get("repins") or {}
    with db.conn() as c:
        _table(c)
        pin = _candidate(c, acc, cfg["accounts"], rcfg.get("cross_save", True))
    if not pin:
        return {"account": acc["id"], "status": "no_pins_to_save"}
    board_acc = {**acc, "board": rcfg.get("board", "Идеи для нейрофото"),
                 "board_description": rcfg.get("board_description", "Вдохновение для нейрофотосессий")}
    status, error = "saved", None
    try:
        cp._run(acc, "PINTEREST_SAVE_PIN", {"pin_id": pin, "board_id": cp.board_id(board_acc)})
    except Exception as e:
        status, error = "error", str(e)[:400]
    with db.conn() as c:
        c.execute("INSERT OR REPLACE INTO repins(account_id,pin_id,status,error,created_at) VALUES(?,?,?,?,?)",
                  (acc["id"], pin, status, error, time.time()))
    return {"account": acc["id"], "pin": pin, "status": status, "error": error}


def today(account_id: str) -> tuple[int, int]:
    """(saved today, errors today)"""
    start = dt.datetime.combine(dt.date.today(), dt.time()).timestamp()
    with db.conn() as c:
        _table(c)
        r = c.execute("SELECT SUM(status='saved'), SUM(status='error') FROM repins WHERE account_id=? "
                      "AND created_at>=?", (account_id, start)).fetchone()
    return int(r[0] or 0), int(r[1] or 0)
