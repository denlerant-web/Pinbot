"""One full posting step for an account: pick photo -> texts -> overlay -> publish (or preview)."""
import datetime as dt
import re
import time
from pathlib import Path
from zoneinfo import ZoneInfo

from . import db, overlay, texts
from .pinterest import Client
from .settings import DATA, dry_run, load_config
from .telegram_source import collect
from .settings import env

PUBLIC = DATA / "public"


def save_public(jpeg: bytes) -> str:
    """Store the image under an unguessable URL (a temporary link for Pinterest to download)."""
    import secrets
    PUBLIC.mkdir(exist_ok=True)
    name = f"{secrets.token_urlsafe(16)}.jpg"
    (PUBLIC / name).write_bytes(jpeg)
    return f'{env("PUBLIC_BASE_URL").rstrip("/")}/img/{name}'


def publish_via_make(acc: dict, account_id: str, photo_id: int, jpeg: bytes, t) -> str:
    """Save the image under an unguessable public URL and hand the pin to a Make scenario."""
    import httpx
    image_url = save_public(jpeg)
    r = httpx.post(acc["make_webhook"], timeout=60, json={
        "account": account_id, "board": acc["board"], "title": t.title, "description": t.description,
        "link": acc.get("link", ""), "alt_text": t.alt_text, "image_url": image_url})
    r.raise_for_status()
    return r.text.strip()[:100] or "sent-to-make"


def account(cfg: dict, account_id: str) -> dict:
    for a in cfg["accounts"]:
        if a["id"] == account_id:
            return a
    raise KeyError(f"Нет аккаунта {account_id} в config.yaml")


def collect_all(cfg: dict | None = None) -> int:
    cfg = cfg or load_config()
    chans = [s["channel"] for s in cfg.get("sources", [])]
    for a in cfg.get("accounts", []):
        chans += [ch for ch in a.get("sources", []) if ch not in chans]
    return collect(chans)


def _posts_today(c, account_id: str, timezone="UTC") -> int:
    now = dt.datetime.now(ZoneInfo(timezone))
    start = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    return c.execute("SELECT COUNT(*) FROM posts WHERE account_id=? AND status='posted' "
                     "AND created_at>=?", (account_id, start)).fetchone()[0]


def daily_limit(acc: dict) -> int:
    """max_per_day, reached gradually: ramp.start pins on day 1, +ramp.step every day. `hard_cap` in the tracked
    config wins over everything, including limits set in the bot (used after a Pinterest block)."""
    limit = _daily_limit(acc)
    return min(limit, hard_cap(acc)) if "hard_cap" in acc else limit


def hard_cap(acc: dict, today: dt.date | None = None) -> int:
    """hard_cap: 30, or a slow ramp after a Pinterest block:
    {start: 30, from: "2026-12-20", hold_days: 7, step: 10, every_days: 3, max: 100}.
    A new block restarts the ramp from that day (state cap_from:<account>)."""
    cap = acc["hard_cap"]
    if not isinstance(cap, dict):
        return int(cap)
    today = today or dt.date.today()
    block = db.get_state(f"cap_from:{acc['id']}")
    if acc.get("plan_since") and (not block or block < acc["plan_since"]):
        # The revised target supersedes only the previous ramp. A new block
        # on or after the revision always starts the account's recovery plan.
        return int(cap["max"])
    first = block or cap.get("from")
    if not first:
        first = today.isoformat()
        db.set_state(f"cap_from:{acc['id']}", first)
    start = dt.date.fromisoformat(first)
    days = (today - start).days - cap.get("hold_days", 7)
    steps = days // cap.get("every_days", 3) + 1 if days >= 0 else 0
    return int(min(cap.get("max", 100), cap["start"] + steps * cap.get("step", 10)))


def _daily_limit(acc: dict) -> int:
    if "limit_override" in acc:
        return acc["limit_override"]
    target = acc.get("max_per_day", 3)
    ramp = acc.get("ramp")
    if not ramp:
        return target
    first = db.get_state(f"first_day:{acc['id']}")
    if not first:
        first = dt.date.today().isoformat()
        db.set_state(f"first_day:{acc['id']}", first)
    days = (dt.date.today() - dt.date.fromisoformat(first)).days
    return min(target, ramp.get("start", 15) + days * ramp.get("step", 15))


def night_count(acc: dict) -> int:
    return int((acc.get("night") or {}).get("per_night", 0))


def _since(c, account_id: str, ts: float) -> int:
    return c.execute("SELECT COUNT(*) FROM posts WHERE account_id=? AND status='posted' AND created_at>=?",
                     (account_id, ts)).fetchone()[0]


def is_due(acc: dict, now: dt.datetime) -> bool:
    """Spread the daily limit evenly over the active hours (window: ["08:00", "23:30"]), and `night.per_night`
    pins over the night window (night: {window: ["00:00", "08:00"], per_night: 18})."""
    if float(db.get_state(f"cooldown:{acc['id']}") or 0) > time.time():
        return False
    plans = [(acc["window"], daily_limit(acc))]
    if night_count(acc):
        plans.append((acc["night"].get("window", ["00:00", "08:00"]), night_count(acc)))
    for window, count in plans:
        a, b = [dt.datetime.combine(now.date(), dt.time.fromisoformat(x), now.tzinfo) for x in window]
        if a <= now <= b:
            with db.conn() as c:
                done = _since(c, acc["id"], a.timestamp())
                if count and acc.get("plan_since"):
                    # Skip missed slots instead of posting back-to-back after deployment.
                    span = (b-a) / count
                    slot = min(count-1, (now-a)//span)
                    if _since(c, acc["id"], (a+span*slot).timestamp()):
                        return False
                    if _since(c, acc["id"], (now-span*0.8).timestamp()):
                        return False
            return done < min(count, count * (now - a) / (b - a) + 1)
    return False


def stock(c, acc):
    """Unused photos from this profile's own channels, including headline fallback."""
    channels = acc.get("sources") or []
    clause = " AND f.channel IN (" + ",".join("?" * len(channels)) + ")" if channels else ""
    return c.execute("""SELECT count(*) FROM photos f WHERE NOT EXISTS (
                     SELECT 1 FROM posts p WHERE p.account_id=? AND p.status='posted'
                     AND p.photo_id=f.id)""" + clause, (acc["id"], *channels)).fetchone()[0]


def _pick_photo(c, account_id: str, need_prompt: bool = False, channels: list | None = None):
    # Prefer photos that no account used yet, so the same image does not appear everywhere at once.
    if channels:  # this account takes photos only from its own channels
        marks = ",".join("?" * len(channels))
        return c.execute(f"""
        SELECT p.*, (SELECT COUNT(*) FROM posts x WHERE x.photo_id=p.id AND x.status='posted') AS uses FROM photos p
        WHERE p.channel IN ({marks}) AND (p.prompt != '' OR ?)
          AND p.id NOT IN (SELECT photo_id FROM posts WHERE account_id=? AND status='posted')
        ORDER BY uses ASC, RANDOM() LIMIT 1""", (*channels, not need_prompt, account_id)).fetchone()
    return c.execute("""
        SELECT p.*, (SELECT COUNT(*) FROM posts x WHERE x.photo_id=p.id AND x.status='posted') AS uses FROM photos p
        WHERE (p.prompt != '' OR ?) AND p.id NOT IN (SELECT photo_id FROM posts WHERE account_id=? AND status='posted')
        ORDER BY uses ASC, RANDOM() LIMIT 1""", (not need_prompt, account_id)).fetchone()


def choose_board(acc: dict, prompt: str) -> str:
    """Topic boards: the first board whose keywords occur in the prompt, else the main board."""
    low = (prompt or "").lower()
    for b in acc.get("boards", []):
        if any(k.lower() in low for k in b.get("keywords", [])):
            return b["name"]
    return acc["board"]


FORMATS = {"9:16": [1000, 1778], "2:3": [1000, 1500]}


def _weighted(weights: dict) -> str:
    import random
    items = [(k, w) for k, w in weights.items() if w]
    return random.choices([k for k, _ in items], weights=[w for _, w in items])[0] if items else ""


def choose_variant(acc: dict) -> str:
    ab = acc.get("ab_test") or {}
    if not ab:
        return "prompt"
    names, weights = zip(*ab.items())
    import random
    return random.choices(names, weights=weights)[0]


def run_once(account_id: str, force_dry: bool | None = None, variant: str | None = None) -> dict:
    cfg = load_config()
    acc = account(cfg, account_id)
    dry = dry_run() if force_dry is None else (force_dry or dry_run())
    if db.get_state("paused") == "1" and force_dry is None:
        return {"account": account_id, "status": "paused"}
    with db.conn() as c:
        if not dry and float(db.get_state(f"cooldown:{account_id}") or 0) > time.time():
            return {"account": account_id, "status": "cooldown"}
        if force_dry is None and _posts_today(c, account_id, cfg.get("timezone", "UTC")) >= daily_limit(acc) + night_count(acc):
            return {"account": account_id, "status": "daily_limit"}
        style = cfg.get("overlay", {}).get("style")
        variant = variant or choose_variant(acc)
        chans = acc.get("sources")
        photo = _pick_photo(c, account_id, need_prompt=style == "prompt" and variant == "prompt", channels=chans)
        if not photo and variant == "prompt":  # no prompt for the rest of the photos: use an "AI photo" headline
            variant = next((v for v in (acc.get("ab_test") or {}) if v != "prompt"), "h1")
            photo = _pick_photo(c, account_id, channels=chans)
        if not photo:
            return {"account": account_id, "status": "no_new_photos"}
        avoid = [r["title"] for r in c.execute("SELECT title FROM posts ORDER BY id DESC LIMIT 30")]
    prompt = photo["prompt"] or ""
    fmt = _weighted(acc.get("format_test") or {}) or "9:16"
    ocfg = {**cfg.get("overlay", {}), **({"canvas": FORMATS[fmt]} if fmt in FORMATS else {})}
    board = choose_board(acc, prompt)
    t = texts.hook_text(prompt, acc) if variant != "prompt" else texts.generate(prompt or photo["caption"], acc, avoid)
    jpeg = overlay.render(Path(photo["path"]).read_bytes(), t.overlay, ocfg, body=prompt,
                          variant=variant)
    result = {"account": account_id, "photo": photo["post_id"], "title": t.title, "variant": variant, "format": fmt,
              "board": board, "description": t.description, "overlay": t.overlay}
    status, pin_id, error = "preview", None, None
    if dry:
        out = DATA / "preview"
        out.mkdir(exist_ok=True)
        path = out / f"{account_id}_{photo['id']}.jpg"
        path.write_bytes(jpeg)
        result["preview_file"] = str(path)
        if env("PUBLIC_BASE_URL"):
            result["preview_url"] = save_public(jpeg)  # open in a browser to see the pin
    else:
        try:
            if acc.get("composio_account"):  # Composio managed OAuth (recommended)
                from . import composio_publisher
                pin_id = composio_publisher.create_pin(
                    {**acc, "board": board, "board_description": next(
                        (b.get("description", "") for b in acc.get("boards", []) if b["name"] == board),
                        acc.get("board_description", ""))}, save_public(jpeg), t)
            elif acc.get("make_webhook"):  # publish through Make's own Pinterest app (no developer keys)
                pin_id = publish_via_make(acc, account_id, photo["id"], jpeg, t)
            else:
                cl = Client(account_id)
                board = cl.board_id(acc["board"], acc.get("board_description", ""))
                pin_id = cl.create_pin(board, jpeg, t.title, t.description, acc.get("link", ""), t.alt_text).get("id")
            status = "posted"
            result["pin_id"] = pin_id
        except Exception as e:  # keep the error in the log, the scheduler continues
            status, error = "error", str(e)[:500]
            result["error"] = error
            if re.search(r"hit a block|rate limit|combat spam", error, re.I):  # Pinterest anti-spam: rest a day
                db.set_state(f"cooldown:{account_id}", time.time() + 24 * 3600)
                local_day = dt.datetime.now(ZoneInfo(cfg.get("timezone","UTC"))).date()
                db.set_state(f"cap_from:{account_id}", local_day.isoformat())  # slow ramp starts again
                result["cooldown"] = True
    with db.conn() as c:
        c.execute("INSERT OR REPLACE INTO posts(account_id,photo_id,status,title,description,overlay,pin_id,"
                  "error,created_at,variant,board,format) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                  (account_id, photo["id"], status, t.title, t.description, t.overlay, pin_id, error, time.time(),
                   variant, board, fmt))
    result["status"] = status
    return result
