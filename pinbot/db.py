"""SQLite storage: tokens, collected photos, post log."""
import sqlite3
import time

from .settings import DATA

SCHEMA = """
CREATE TABLE IF NOT EXISTS tokens(account_id TEXT PRIMARY KEY, access TEXT, refresh TEXT,
  expires_at REAL, refresh_expires_at REAL, username TEXT);
CREATE TABLE IF NOT EXISTS photos(id INTEGER PRIMARY KEY, channel TEXT, post_id TEXT UNIQUE,
  url TEXT, caption TEXT, path TEXT, fetched_at REAL);
CREATE TABLE IF NOT EXISTS posts(id INTEGER PRIMARY KEY, account_id TEXT, photo_id INTEGER,
  status TEXT, title TEXT, description TEXT, overlay TEXT, pin_id TEXT, error TEXT, created_at REAL,
  UNIQUE(account_id, photo_id));
CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY, value TEXT);
"""


def conn() -> sqlite3.Connection:
    c = sqlite3.connect(DATA / "pinbot.db", timeout=30)  # wait for another writer instead of failing
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    cols = {r[1] for r in c.execute("PRAGMA table_info(photos)")}
    if "prompt" not in cols:
        c.execute("ALTER TABLE photos ADD COLUMN prompt TEXT DEFAULT ''")
    pcols = {r[1] for r in c.execute("PRAGMA table_info(posts)")}
    for col in ("variant", "board", "format"):
        if col not in pcols:
            c.execute(f"ALTER TABLE posts ADD COLUMN {col} TEXT DEFAULT ''")
    # Pins that were created but failed the old board check are real pins: count them as posted.
    for r in c.execute("SELECT id, error FROM posts WHERE status='error' AND error LIKE 'Пин отправлен%'").fetchall():
        import re
        m = re.search(r"'id': '(\d+)'", r["error"] or "")
        c.execute("UPDATE posts SET status='posted', pin_id=COALESCE(pin_id, ?) WHERE id=?",
                  (m.group(1) if m else None, r["id"]))
    return c


def save_tokens(account_id, tok: dict, username: str = "") -> None:
    now = time.time()
    with conn() as c:
        old = c.execute("SELECT * FROM tokens WHERE account_id=?", (account_id,)).fetchone()
        refresh = tok.get("refresh_token") or (old["refresh"] if old else None)
        rexp = now + tok["refresh_token_expires_in"] if tok.get("refresh_token_expires_in") else (
            old["refresh_expires_at"] if old else None)
        c.execute("INSERT OR REPLACE INTO tokens VALUES(?,?,?,?,?,?)",
                  (account_id, tok["access_token"], refresh, now + tok.get("expires_in", 2592000), rexp,
                   username or (old["username"] if old else "")))


def get_tokens(account_id):
    with conn() as c:
        return c.execute("SELECT * FROM tokens WHERE account_id=?", (account_id,)).fetchone()


def get_state(key, default=None):
    with conn() as c:
        r = c.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return r["value"] if r else default


def set_state(key, value) -> None:
    with conn() as c:
        c.execute("INSERT OR REPLACE INTO state VALUES(?,?)", (key, str(value)))
