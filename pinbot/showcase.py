"""Telegram showcase channel: the control bot posts photo + prompt into Denis's public channel.

Dzen has no public API. Its official sync bot (@zen_sync_bot) copies every new post of a linked public Telegram
channel to the Dzen blog: text + picture becomes an article, the first sentence (up to 140 characters) its title.
So posting here also publishes on Dzen, with nothing else to log into.

The channel is found by itself: when the owner makes the control bot an admin of a channel, the bot remembers it
(telegram_bot.handle -> remember_channel). Config `showcase:` sets how many posts a day and the link.
"""
import datetime as dt
import json
import random
import re
import time
from pathlib import Path

from . import db
from .settings import dry_run, load_config

ACCOUNT = "tg:showcase"  # posts table key; stats for Pinterest skip accounts starting with "tg:"
CAPTION_MAX = 1024        # Telegram photo caption limit
TITLE_MAX = 140           # Dzen takes the first sentence, up to 140 characters, as the article title

_TITLES = ["Промпт для нейрофото: {look}", "Нейрофото по промпту: {look}", "Готовый промпт для AI-фото: {look}",
           "Нейрофотосессия: {look}, промпт внутри", "Как сделать такое нейрофото: {look}"]
_CTA = ["Сделать такое же фото со своим лицом можно в Telegram-боте: {link}",
        "Повторить это фото по своему селфи: {link}",
        "Хотите такое фото с собой? Бот сделает его за пару минут: {link}"]


def settings() -> dict:
    cfg = load_config()
    s = {"enabled": False, "per_day": 12, "window": ["09:00", "22:00"],
         "link": "https://t.me/soulneuro_ai?start=s_dzen", **(cfg.get("showcase") or {})}
    on = db.get_state("showcase_on")  # the bot's on/off button wins over the config
    if on in ("0", "1"):
        s["enabled"] = on == "1"
    lim = db.get_state("limit:showcase")
    if lim not in (None, ""):
        s["per_day"] = int(lim)
    return s


def channel() -> dict:
    """The channel the bot posts to: {"id", "title", "username"}; empty until the bot is made an admin."""
    s = load_config().get("showcase") or {}
    if s.get("channel"):
        return {"id": s["channel"], "title": s["channel"], "username": str(s["channel"]).lstrip("@")}
    try:
        return json.loads(db.get_state("showcase_channel") or "{}")
    except ValueError:
        return {}


def remember_channel(chat: dict, can_post: bool) -> None:
    db.set_state("showcase_channel", json.dumps({"id": chat["id"], "title": chat.get("title", ""),
                                                  "username": chat.get("username", ""), "can_post": can_post}))


def _account(s: dict) -> dict:
    return {"id": ACCOUNT, "window": s["window"], "max_per_day": s["per_day"]}


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def title(prompt: str) -> str:
    """One sentence with no inner full stops, so Dzen uses all of it as the title."""
    from .texts import look_phrase
    look = _clean(look_phrase(prompt, 90)).replace("…", "")
    look = re.split(r"[.!?]", look)[0].strip(" ,-—") if look else ""
    if not look or not re.search(r"[а-яё]", look.lower()):
        look = random.choice(["стильный портрет", "атмосферный образ", "фото как с обложки"])
    look = look[0].lower() + look[1:]
    t = random.choice(_TITLES).format(look=look)
    if len(t) > TITLE_MAX - 1:
        t = t[:TITLE_MAX - 2].rsplit(" ", 1)[0].rstrip(" ,-—")
    return t + "."


def caption(prompt: str, link: str) -> str:
    head = title(prompt)
    cta = random.choice(_CTA).format(link=link)
    intro = "Это фото сделано нейросетью. Скопируйте промпт и попробуйте со своим фото."
    body = _clean(prompt)
    room = CAPTION_MAX - len(head) - len(intro) - len(cta) - len("\n\n\n\nПромпт:\n\n\n")
    if len(body) > room:
        body = body[:max(room - 1, 0)].rsplit(" ", 1)[0] + "…"
    parts = [head, intro] + ([f"Промпт:\n{body}"] if body else []) + [cta]
    return "\n\n".join(parts)[:CAPTION_MAX]


def _send_photo(chat_id, path: str, text: str) -> str:
    import httpx
    from .telegram_bot import API, token
    with open(path, "rb") as f:
        r = httpx.post(API.format(token=token(), method="sendPhoto"), timeout=120,
                       data={"chat_id": str(chat_id), "caption": text}, files={"photo": ("photo.jpg", f, "image/jpeg")})
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError(f"sendPhoto: {data.get('description')}")
    return str(data["result"]["message_id"])


def post_once(force: bool = False) -> dict:
    """Post one photo to the channel. force=True posts now (the owner's test button), ignoring time and limits,
    but never when publishing is switched off (live: false) or no channel is connected."""
    s = settings()
    ch = channel()
    if not ch.get("id"):
        return {"status": "no_channel"}
    if not force and (not s["enabled"] or db.get_state("paused") == "1"):
        return {"status": "off"}
    from .pipeline import _pick_photo, _posts_today, daily_limit
    with db.conn() as c:
        if not force and _posts_today(c, ACCOUNT) >= daily_limit(_account(s)):
            return {"status": "daily_limit"}
        photo = _pick_photo(c, ACCOUNT, need_prompt=True, channels=s.get("sources")) or \
            _pick_photo(c, ACCOUNT, channels=s.get("sources"))
    if not photo:
        return {"status": "no_new_photos"}
    text = caption(photo["prompt"] or "", s["link"])
    status, msg_id, error = "preview", None, None
    if not dry_run():
        try:
            if not Path(photo["path"]).exists():
                raise RuntimeError(f"нет файла фото {photo['path']}")
            msg_id = _send_photo(ch["id"], photo["path"], text)
            status = "posted"
        except Exception as e:
            status, error = "error", str(e)[:500]
    with db.conn() as c:
        c.execute("INSERT OR REPLACE INTO posts(account_id,photo_id,status,title,description,overlay,pin_id,"
                  "error,created_at,variant,board,format) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                  (ACCOUNT, photo["id"], status, text.split("\n", 1)[0], text, "", msg_id, error, time.time(),
                   "showcase", str(ch.get("username") or ch.get("id")), "photo"))
    return {"status": status, "photo": photo["post_id"], "message_id": msg_id, "error": error, "caption": text}


def tick(now: dt.datetime) -> dict | None:
    s = settings()
    if not s["enabled"] or not channel().get("id") or db.get_state("paused") == "1":
        return None
    from .pipeline import is_due
    if not is_due(_account(s), now):
        return None
    return post_once()


def today() -> tuple[int, int]:
    from .pipeline import _posts_today, daily_limit
    with db.conn() as c:
        return _posts_today(c, ACCOUNT), daily_limit(_account(settings()))
