"""Independent, persistent YouTube queue. A lost upload response must not trigger a replay."""

import datetime as dt
import hashlib
import secrets
import tempfile
import time
from contextlib import closing, contextmanager
from html import escape
from pathlib import Path

from . import crm, db, soul_video
from . import youtube_api as yt
from .settings import dry_run

SCHEMA = """
CREATE TABLE IF NOT EXISTS yt_settings(
    owner TEXT PRIMARY KEY, uid TEXT, ca TEXT, channel TEXT, name TEXT, paused INT DEFAULT 0,
    slots TEXT NOT NULL DEFAULT '12:00', pending_uid TEXT);
CREATE TABLE IF NOT EXISTS yt_jobs(
    id TEXT PRIMARY KEY, owner TEXT NOT NULL, channel TEXT NOT NULL, file_id TEXT, file_key TEXT,
    title TEXT, description TEXT, privacy TEXT, due INTEGER, state TEXT NOT NULL DEFAULT 'queued',
    changed INTEGER, reason TEXT, video TEXT, digest TEXT, visibility TEXT);
CREATE INDEX IF NOT EXISTS yt_due ON yt_jobs(owner,channel,state,due);
CREATE UNIQUE INDEX IF NOT EXISTS yt_unique ON yt_jobs(owner,channel,file_key)
 WHERE state NOT IN ('cancelled','failed');
"""
ERRORS = {
    "project": "Нужен ключ проекта Composio на сервере.",
    "auth": "Не удалось создать ссылку. Проверь подключение YouTube в Composio.",
    "pending": "Подключение ещё не подтверждено. Заверши вход через Google и проверь снова.",
    "channel": "Не удалось подтвердить выбранный канал. Проверь доступ YouTube в Composio.",
    "format": "Нужен вертикальный или квадратный MP4 до 3 минут и 20 МБ.",
    "download": "Не удалось получить ролик из Telegram.",
    "file": "Не удалось подготовить файл для Composio.",
    "duplicate": "Этот ролик уже стоит в очереди или был загружен.",
    "unknown": "Не удалось подтвердить результат загрузки. Проверь YouTube Studio. Автоповтора не будет.",
    "changed": "Очередь или настройки изменились. Проверь расписание ещё раз.",
    "active": "Сначала дождись завершения очереди или убери запланированные ролики.",
    "provider": "Не удалось связаться с Composio. Проверь подключение и доступные лимиты.",
    "interrupted": "Подготовка была прервана. Можно добавить ролик заново.",
}


@contextmanager
def database():
    with closing(db.conn()) as c:
        c.executescript(SCHEMA)
        with c:
            yield c


def get(c, owner):
    return dict(c.execute("SELECT * FROM yt_settings WHERE owner=?", (owner,)).fetchone())


def settings(owner):
    with database() as c:
        c.execute("INSERT OR IGNORE INTO yt_settings(owner) VALUES(?)", (owner,))
        return get(c, owner)


def bind(owner, link):
    with database() as c:
        c.execute("BEGIN IMMEDIATE")
        old = get(c, owner)
        if old["pending_uid"] != link["uid"]:
            raise yt.Issue("changed")
        if (
            old["channel"] != link["channel"]
            and c.execute(
                """SELECT 1 FROM yt_jobs WHERE owner=?
            AND state IN ('queued','preparing','sending')""",
                (owner,),
            ).fetchone()
        ):
            raise yt.Issue("active")
        c.execute(
            """UPDATE yt_settings SET uid=?,ca=?,channel=?,name=?,pending_uid=NULL WHERE owner=?""",
            (link["uid"], link["ca"], link["channel"], link["name"], owner),
        )


def stamp(ts):
    return dt.datetime.fromtimestamp(ts, crm.ZONE).strftime("%d.%m · %H:%M")


def plan(c, config, n, now):
    if not config["slots"].strip():
        raise yt.Issue("changed")
    day = dt.datetime.fromtimestamp(now, crm.ZONE).date()
    used = {
        r[0]
        for r in c.execute(
            """SELECT due FROM yt_jobs WHERE owner=? AND channel=?
            AND state NOT IN ('cancelled','failed') AND due>=?""",
            (config["owner"], config["channel"], now),
        )
    }
    result = []
    while len(result) < n:
        for clock in config["slots"].split():
            h, m = map(int, clock.split(":"))
            ts = crm.stamp(day, h, m)
            if ts >= now + 60 and ts not in used:
                result.append(ts)
                if len(result) == n:
                    break
        day += dt.timedelta(days=1)
    return result


def enqueue(owner, draft):
    now = int(time.time())
    with database() as c:
        c.execute("BEGIN IMMEDIATE")
        cfg = get(c, owner)
        if (
            not cfg["channel"]
            or cfg["channel"] != draft["channel"]
            or cfg["ca"] != draft["ca"]
            or cfg["slots"] != draft["slots"]
            or draft["privacy"] not in yt.PRIVACY
        ):
            raise yt.Issue("changed")
        for v in draft["items"]:
            if c.execute(
                """SELECT 1 FROM yt_jobs WHERE owner=? AND channel=? AND file_key=?
                    AND state NOT IN ('cancelled','failed')""",
                (owner, cfg["channel"], v["key"]),
            ).fetchone():
                raise yt.Issue("duplicate")
        if not draft["items"] or draft["times"] != plan(c, cfg, len(draft["items"]), now):
            raise yt.Issue("changed")
        for v, due in zip(draft["items"], draft["times"]):
            c.execute(
                """INSERT INTO yt_jobs(id,owner,channel,file_id,file_key,title,description,privacy,due,changed)
                     VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (
                    secrets.token_hex(8),
                    owner,
                    cfg["channel"],
                    v["file"],
                    v["key"],
                    v["title"],
                    v["description"],
                    draft["privacy"],
                    due,
                    now,
                ),
            )


def status(owner):
    if not owner:
        return {}
    with database() as c:
        row = c.execute("SELECT channel,paused,slots FROM yt_settings WHERE owner=?", (owner,)).fetchone()
        counts = dict(
            c.execute("SELECT state,count(*) FROM yt_jobs WHERE owner=? GROUP BY state", (owner,))
        )
        last = c.execute(
            "SELECT reason FROM yt_jobs WHERE owner=? ORDER BY changed DESC,rowid DESC LIMIT 1", (owner,)
        ).fetchone()
    return {
        "connected": bool(row and row["channel"]),
        "paused": bool(row and row["paused"]),
        "schedule": row["slots"] if row else "12:00",
        "counts": counts,
        "error": last[0] if last else None,
    }


def _claim(owner, now):
    with database() as c:
        c.execute("BEGIN IMMEDIATE")
        cfg = c.execute(
            "SELECT * FROM yt_settings WHERE owner=? AND channel IS NOT NULL", (owner,)
        ).fetchone()
        if not cfg:
            return None
        # Recover interrupted attempts only after a lease, without ever re-uploading.
        stale = c.execute(
            """SELECT * FROM yt_jobs WHERE owner=? AND state IN ('preparing','sending')
                AND changed<? LIMIT 1""",
            (owner, now - 1800),
        ).fetchone()
        if stale:
            uncertain = stale["state"] == "sending"
            reason = "unknown" if uncertain else "interrupted"
            c.execute(
                "UPDATE yt_jobs SET state=?,reason=?,changed=?,file_id=NULL WHERE id=?",
                ("uncertain" if uncertain else "failed", reason, now, stale["id"]),
            )
            return {"notice": ERRORS[reason]}
        if cfg["paused"]:
            return None
        rows = c.execute(
            """SELECT * FROM yt_jobs WHERE owner=? AND channel=? AND state='queued' AND due<=?
                 ORDER BY due""",
            (owner, cfg["channel"], now),
        ).fetchall()
        if not rows:
            return None
        if rows[0]["due"] < now - 900 or len(rows) > 1:
            times = plan(c, cfg, len(rows), now)
            c.executemany(
                "UPDATE yt_jobs SET due=? WHERE id=?", [(t, j["id"]) for t, j in zip(times, rows)]
            )
            return {
                "notice": f"Пропущенные публикации перенесены на свободное время · {len(rows)}. Проверь /youtube."
            }
        job = dict(rows[0])
        c.execute("UPDATE yt_jobs SET state='preparing',changed=? WHERE id=?", (now, job["id"]))
        return {"job": job, "cfg": dict(cfg)}


def _sending(job, cfg, digest, *, commit=True):
    from . import telegram_bot as tg

    if tg.owner() != job["owner"] or dry_run():
        return False
    with database() as c:
        c.execute("BEGIN IMMEDIATE")
        current = get(c, job["owner"])
        if current["paused"] or current["ca"] != cfg["ca"] or current["channel"] != job["channel"]:
            return False
        if c.execute(
            """SELECT 1 FROM yt_jobs WHERE owner=? AND channel=? AND digest=?
                        AND state IN ('done','sending','uncertain')""",
            (job["owner"], job["channel"], digest),
        ).fetchone():
            raise yt.Issue("duplicate")
        if not commit:
            return bool(
                c.execute(
                    "SELECT 1 FROM yt_jobs WHERE id=? AND state='preparing'", (job["id"],)
                ).fetchone()
            )
        return bool(
            c.execute(
                """UPDATE yt_jobs SET state='sending',digest=?,changed=?
              WHERE id=? AND state='preparing'""",
                (digest, int(time.time()), job["id"]),
            ).rowcount
        )


def _publish(job, cfg):
    state, reason, vid, visibility = "failed", "channel", None, None
    try:
        api = yt.client()
        if yt.channel(api, cfg)[0] != job["channel"]:
            raise yt.Issue("channel")
        reason = "download"
        data = soul_video.download(job["file_id"])
        if not data or len(data) > yt.LIMIT:
            raise yt.Issue("format")
        digest = hashlib.sha256(data).hexdigest()
        with tempfile.TemporaryDirectory(prefix="jarvis-short-") as root:
            path = Path(root) / "short.mp4"
            path.write_bytes(data)
            yt.inspect(path)
            reason = "file"
            media = yt.upload_file(api, path) if _sending(job, cfg, digest, commit=False) else None
        if not media or not _sending(job, cfg, digest):
            with database() as c:
                c.execute(
                    "UPDATE yt_jobs SET state='queued' WHERE id=? AND state='preparing'", (job["id"],)
                )
            return ""
        state, reason = "uncertain", "unknown"
        vid = yt.upload(api, cfg, job, media)
        state, reason = "done", None
    except Exception as exc:  # noqa: BLE001 - an interrupted provider call may have published
        if state == "failed" and isinstance(exc, yt.Issue) and str(exc) in ERRORS:
            reason = str(exc)
    with database() as c:
        c.execute(
            """UPDATE yt_jobs SET state=?,reason=?,video=?,file_id=NULL,changed=? WHERE id=?
                     AND state IN ('preparing','sending')""",
            (state, reason, vid, int(time.time()), job["id"]),
        )
    label = escape(job["title"])
    if not vid:
        return f"{label}\n{ERRORS[reason]}"
    try:
        visibility = yt.visibility(api, cfg, vid)
        if visibility not in (*yt.PRIVACY, "rejected"):
            visibility = None
        with database() as c:
            c.execute("UPDATE yt_jobs SET visibility=? WHERE id=?", (visibility, job["id"]))
    except Exception:  # noqa: BLE001 - metadata checks must never replay the upload
        visibility = None
    note = yt.PRIVACY.get(visibility, "Статус уточни в YouTube Studio")
    if visibility == "rejected":
        note = "YouTube отклонил загрузку. Проверь Studio."
    elif visibility and visibility != job["privacy"]:
        note = "Видимость отличается от выбранной · " + note
    return f'<a href="https://youtu.be/{vid}">{label}</a>\nВидео передано YouTube. {note}'


def tick():
    from . import telegram_bot as tg

    owner = tg.owner()
    if not owner or dry_run():
        return
    task = _claim(owner, int(time.time()))
    if task:
        text = task["notice"] if "notice" in task else _publish(task["job"], task["cfg"])
        if text and tg.owner() == owner:
            tg.send("<b>YouTube Shorts</b>\n\n" + text, owner, parse_mode="HTML")
