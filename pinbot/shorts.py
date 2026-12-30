"""Owner-only Telegram controls for YouTube Shorts."""

import re
import secrets
import threading
import time
from html import escape

from . import shorts_queue as queue
from . import shorts_series
from . import youtube_api as yt

_drafts = {}
_links = {}
_busy = set()
STATES = {
    "queued": "В очереди",
    "preparing": "Подготовка",
    "sending": "Отправка",
    "done": "Загружено",
    "failed": "Ошибка",
    "uncertain": "Проверь Studio",
    "cancelled": "Отменено",
}


def button(label, action):
    return {"text": label, "callback_data": "yt:" + action}


def clear(chat):
    _drafts.pop(chat, None)


def remember(chat, draft):
    draft["expires"] = int(time.time()) + 7 * 86400
    queue.save_draft(chat, draft)
    _drafts[chat] = draft


def start_batch(chat, mid=None, token=None, mode="series"):
    from . import telegram_bot as tg

    if chat != tg.owner():
        return
    cfg = queue.settings(chat)
    if not cfg["channel"]:
        return home(chat, mid)
    draft = queue.load_draft(chat, cfg, mode)
    if draft is None:
        pairs = None
        if mode == "series":
            pairs = shorts_series.open_series(token or "")
            if not pairs:
                return screen(chat, mid, "Открой личную ссылку на подборку из чата с ChatGPT.")
        draft = {
            "mode": mode,
            "channel": cfg["channel"],
            "ca": cfg["ca"],
            "items": [],
            "privacy": "private",
            "template": cfg["template"],
            "series": pairs,
        }
    draft["nonce"] = secrets.token_hex(6)
    draft.pop("times", None)
    remember(chat, draft)
    n = len(draft["items"])
    if n == 10:
        return review(chat, mid, cfg, draft)
    if mode == "series":
        return collect(
            chat,
            draft,
            label(cfg) + "\n\n<b>Подборка SOUL · 10 описаний</b>\n"
            f"Получено видео · {n} из 10\n\n"
            "Перешли оставшиеся видео в порядке списка без подписей. Можно выделить несколько сразу. "
            "Или ответь знаком + на каждое старое видео в этом чате.\n\n"
            f"<b>Сейчас №{n + 1}</b> · {escape(draft['series'][n][0])}\n\n"
            "<i>После десятого файла покажу даты и описания. Продолжить в течение 7 дней — /soul10.</i>",
            mid,
        )
    if n:
        return collect(chat, draft, mid=mid)
    return screen(
        chat,
        mid,
        label(cfg) + "\n\nПришли до 10 видео по одному или альбомом. "
        "Вертикальные или квадратные MP4 до 3 минут и 20 МБ каждый.\n\n"
        "<b>Подпись к видео</b>\nПервая строка до 100 символов — название, остальные — описание. "
        "Если первая строка длиннее, сохраню всю подпись в описании. "
        "Без названия возьму имя файла или «SOUL · Shorts». Если описания нет, подставлю шаблон.\n\n"
        "<i>Черновик хранится 7 дней. Подтверди расписание перед отправкой.</i>",
    )


def screen(chat, mid, text, rows=None):
    from . import telegram_bot as tg

    if chat == tg.owner():
        tg._screen(
            chat,
            mid,
            "<b>▶️ YouTube Shorts</b>\n\n" + text,
            rows or [[button("‹ YouTube", "home")]],
            parse_mode="HTML",
        )


def label(cfg):
    return f'<a href="https://www.youtube.com/channel/{cfg["channel"]}">{escape(cfg["name"])}</a>'


def home(chat, mid=None, notice=""):
    from . import telegram_bot as tg

    if chat != tg.owner():
        return
    clear(chat)
    cfg = queue.settings(chat)
    rows = []
    if cfg["channel"]:
        details = queue.status(chat)
        counts = details["counts"]
        status = "На паузе" if cfg["paused"] else "По расписанию"
        if queue.dry_run():
            status = "Тестовый режим · отправка отключена"
        text = (
            label(cfg) + f"\n{status}  •  <b>{counts.get('queued', 0)}</b> в очереди\n\n"
            f"<b>Один ролик в день · мск</b>\n{schedule_text(cfg)}\n\n"
            "<i>Если под видео нет описания, добавлю текст из шаблона.</i>"
        )
        rows = [
            [
                button(
                    "Продолжить загрузку" if details["drafts"].get("normal") else "＋ Добавить видео",
                    "new",
                )
            ],
            [button("Очередь", "jobs:0"), button("Расписание", "slots")],
            [button("Описание Shorts", "description")],
            [
                button("▶ Возобновить", "resume") if cfg["paused"] else button("Ⅱ Пауза", "pause"),
                button("Сменить канал", "auth"),
            ],
        ]
        if "series" in details["drafts"]:
            rows.insert(0, [button(f"Подборка SOUL · {details['drafts']['series']} из 10", "series")])
    else:
        text = (
            "Подключи Google-аккаунт и выбери канал для коротких видео. "
            "Подтверди канал здесь после входа.\n\n<i>Ролики из Pinterest сюда не попадают.</i>"
        )
        rows = [[button("Подключить через Composio", "auth")]]
    if cfg["pending_uid"]:
        rows.append([button("Проверить канал", "check")])
    screen(chat, mid, (notice + "\n\n" if notice else "") + text, rows + [[tg.main_button()]])


def connect(chat, check, cfg):
    from . import telegram_bot as tg

    if chat in _busy:
        return
    _busy.add(chat)

    def run():
        try:
            if check:
                uid = cfg["pending_uid"]
                if not uid:
                    raise yt.Issue("pending")
                link = yt.discover(uid)
                nonce = secrets.token_hex(8)
                _links[chat] = (nonce, time.time() + 900, link)
                screen(
                    chat,
                    None,
                    "Проверь канал Google\n\n" + label(link) + "\n<code>" + link["channel"] + "</code>",
                    [[button("Подтвердить канал", "bind:" + nonce)], [button("Назад", "home")]],
                )
            else:
                uid = "jarvis-yt-" + secrets.token_hex(12)
                url = yt.authorize(uid)
                if chat != tg.owner():
                    return
                with queue.database() as c:
                    c.execute("UPDATE yt_settings SET pending_uid=? WHERE owner=?", (uid, chat))
                screen(
                    chat,
                    None,
                    "Выбери канал в Google, разреши загрузку видео и вернись сюда. "
                    "Не пересылай личную ссылку.",
                    [
                        [{"text": "Войти через Google ↗", "url": url}],
                        [button("Проверить канал", "check")],
                        [button("Назад", "home")],
                    ],
                )
        except Exception as exc:  # noqa: BLE001 - never echo an SDK response into Telegram
            code = "provider" if check else "auth"
            screen(
                chat,
                None,
                queue.ERRORS.get(str(exc), queue.ERRORS[code]),
                ([[button("Проверить снова", "check")]] if check else [])
                + [[button("‹ YouTube", "home")]],
            )
        finally:
            _busy.discard(chat)

    threading.Thread(target=run, daemon=True).start()


def schedule_text(cfg):
    pairs = queue.week_text(cfg["slots"]).split("  ·  ")
    return "\n".join("    ".join(pairs[i : i + 2]) for i in range(0, 7, 2))


def describe(text):
    text = text.strip()
    if not re.search(r"(?<!\w)#shorts\b", text, re.IGNORECASE):
        text += "\n\n#Shorts"
    return text


def visible(text):
    # Keep even ampersand-heavy captions within Telegram's HTML message limit.
    safe = escape(text, quote=False)
    return safe if len(safe) < 2550 else escape(text.replace("&", "＆"), quote=False)


def save_description(chat, text):
    from . import telegram_bot as tg

    if chat != tg.owner():
        return
    cfg = queue.settings(chat)
    if not cfg["channel"]:
        return home(chat)
    if not text.strip() or len(text) > 1200 or "<" in text or ">" in text:
        return screen(chat, None, "Пришли текст до 1200 символов без знаков &lt; и &gt;.")
    with queue.database() as c:
        c.execute(
            "INSERT OR REPLACE INTO yt_templates(owner,channel,description) VALUES(?,?,?)",
            (chat, cfg["channel"], describe(text)),
        )
    tg._waiting.pop(chat, None)
    home(chat, notice="✓ Шаблон сохранён для новых роликов.")


def slots(chat, text):
    from . import telegram_bot as tg

    if chat != tg.owner():
        return
    values = text.replace(",", " ").split()
    if len(values) not in (1, 7) or not all(
        re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", x) for x in values
    ):
        return screen(
            chat,
            None,
            "Укажи одно время на все дни или семь значений с понедельника по воскресенье. Формат <code>19:00</code>.",
        )
    if len(values) == 1:
        values *= 7
    with queue.database() as c:
        c.execute("UPDATE yt_settings SET slots=? WHERE owner=?", ("|".join(values), chat))
    tg._waiting.pop(chat, None)
    home(chat, notice="✓ Расписание для новых видео сохранено.")


def collect(chat, draft, notice="", mid=None):
    n = len(draft["items"])
    rows = (
        [
            [
                button(f"Далее · {n}", "review:" + draft["nonce"]),
                button("Убрать последний", "undo:" + draft["nonce"]),
            ]
        ]
        if n
        else []
    )
    if draft["mode"] == "series" and 0 < n < 10:
        rows = [[button("Убрать последний", "undo:" + draft["nonce"])]]
        if not notice:
            notice = f"✓ Видео {n} из 10 · {escape(draft['series'][n - 1][0])}\n\nДалее №{n + 1} · {escape(draft['series'][n][0])}"
    screen(
        chat, mid, notice or f"Добавлено видео · {n} из 10", rows + [[button("Сохранить и выйти", "home")]]
    )


def receive(chat, vid, msg):
    from . import telegram_bot as tg

    draft = _drafts.get(chat)
    if (
        not draft
        or chat != tg.owner()
        or msg.get("business_connection_id")
        or msg.get("sender_business_bot")
    ):
        return False
    if draft["expires"] < time.time():
        home(chat, notice="Черновик истёк. Добавь ролики заново.")
        return True
    key = vid.get("file_unique_id")
    if (
        not key
        or not vid.get("file_id")
        or vid.get("mime_type", "video/mp4") != "video/mp4"
        or vid.get("file_size", 0) > yt.LIMIT
        or vid.get("duration", 0) > 180
        or vid.get("width", 0) > vid.get("height", 0)
    ):
        collect(chat, draft, queue.ERRORS["format"])
        return True
    if len(draft["items"]) >= 10:
        collect(chat, draft, "Уже добавлено 10 видео. Сначала заверши эту подборку.")
        return True
    with queue.database() as c:
        exists = c.execute(
            """SELECT 1 FROM yt_jobs WHERE owner=? AND channel=? AND file_key=?
                   AND state NOT IN ('cancelled','failed')""",
            (chat, draft["channel"], key),
        ).fetchone()
    if exists or any(x["key"] == key for x in draft["items"]):
        collect(chat, draft, "Этот ролик уже добавлен.")
        return True
    caption = (msg.get("caption") or "").replace("<", "").replace(">", "").strip()
    first, _, body = caption.partition("\n")
    filename = re.sub(r"(?i)\.mp4$", "", vid.get("file_name", "")).replace("<", "").replace(">", "")
    title = (first.strip() or " ".join(filename.split()) or "SOUL · Shorts")[:100]
    description = describe(body.strip() or draft["template"])
    if len(first) > 100:
        # A long caption is already a description. Keep the whole text in it.
        description = describe(caption)
    if draft["mode"] == "series":
        title, description = draft["series"][len(draft["items"])]
    draft["items"].append({"key": key, "file": vid["file_id"], "title": title, "description": description})
    draft.pop("times", None)
    draft["nonce"] = secrets.token_hex(6)
    remember(chat, draft)
    if draft["mode"] == "series" and len(draft["items"]) == 10:
        review(chat, None, queue.settings(chat), draft)
        return True
    collect(chat, draft)
    return True


def review(chat, mid, cfg, draft):
    with queue.database() as c:
        draft["times"] = queue.plan(c, cfg, len(draft["items"]), int(time.time()))
    nonce = secrets.token_hex(6)
    draft.update(nonce=nonce, slots=cfg["slots"])
    remember(chat, draft)
    privacy = yt.PRIVACY[draft["privacy"]]
    lines = [label(cfg), f"Видимость · <b>{privacy}</b>", "", "<b>Один ролик в день · мск</b>"]
    for i, (when, item) in enumerate(zip(draft["times"], draft["items"]), 1):
        lines.append(f"{i}. {queue.stamp(when)}  —  {escape(item['title'], quote=False)}")
    if cfg["paused"]:
        lines.append("\n⏸ Канал на паузе")
    descriptions = {item["description"] for item in draft["items"]}
    if len(descriptions) == 1 and len(next(iter(descriptions))) <= 550:
        lines.extend(["\n<b>Описание</b>", visible(next(iter(descriptions)))])
    else:
        lines.append("\n<i>Проверь описания перед подтверждением.</i>")
    lines.append(
        "\nВидео будут переданы через Composio в YouTube. Проверь права на материалы и настройки аудитории в Studio."
    )
    rows = [
        [
            button(("✓ " if p == draft["privacy"] else "") + name, f"{p}:{nonce}")
            for p, name in yt.PRIVACY.items()
        ],
        [button("Проверить описания", "desc0:" + nonce)],
        [button("В очередь · " + privacy, "confirm:" + nonce)],
        [button("Убрать последний", "undo:" + nonce), button("Сохранить и выйти", "home")],
    ]
    text = "\n".join(lines)
    if len(text) > 3800:
        text = text.replace("&amp;", "＆")
    screen(chat, mid, text, rows)


def jobs(chat, mid, cfg, page):
    with queue.database() as c:
        data = c.execute(
            """SELECT * FROM yt_jobs WHERE owner=? AND channel=? AND state!='cancelled'
                ORDER BY CASE WHEN state IN ('queued','sending','preparing') THEN due ELSE 9999999999 END,
                changed DESC LIMIT 6 OFFSET ?""",
            (chat, cfg["channel"], page * 5),
        ).fetchall()
    lines = ["<b>Очередь и история · мск</b>" if data else "Здесь пока нет видео."]
    rows = []
    for i, r in enumerate(data[:5], 1):
        title = escape(r["title"])
        if r["video"]:
            title = f'<a href="https://youtu.be/{r["video"]}">{title}</a>'
        lines.append(f"\n<b>{i}.</b> {title}\n{queue.stamp(r['due'])} · {STATES[r['state']]}")
        if r["state"] == "queued":
            rows.append([button(f"Убрать №{i} · " + r["title"][:24], "drop:" + r["id"])])
        if r["reason"]:
            lines.append(queue.ERRORS[r["reason"]])
        elif r["state"] == "done":
            lines.append(yt.PRIVACY.get(r["visibility"], "Проверь статус в Studio"))
        else:
            lines.append(yt.PRIVACY[r["privacy"]])
    nav = ([button("‹", "jobs:" + str(page - 1))] if page else []) + (
        [button("›", "jobs:" + str(page + 1))] if len(data) > 5 else []
    )
    if nav:
        rows.append(nav)
    screen(chat, mid, "\n".join(lines), rows + [[button("‹ YouTube", "home")]])


def click(chat, value, mid):
    from . import telegram_bot as tg

    if chat != tg.owner():
        return
    action, _, arg = value.partition(":")
    cfg = queue.settings(chat)
    if action not in (*yt.PRIVACY, "confirm", "review", "undo") and not re.fullmatch("desc[0-9]", action):
        clear(chat)
    try:
        if action in ("auth", "check"):
            screen(chat, mid, "Проверяю канал…" if action == "check" else "Готовлю ссылку для входа…")
            return connect(chat, action == "check", cfg)
        if action == "bind":
            nonce, expiry, link = _links.get(chat, (None, 0, None))
            if nonce != arg or expiry < time.time():
                raise yt.Issue("pending")
            queue.bind(chat, link)
            _links.pop(chat, None)
            return home(chat, mid, "✓ Канал подключён.")
        if not cfg["channel"] or action == "home":
            return home(chat, mid)
        if action in ("new", "series"):
            return start_batch(chat, mid, mode="normal" if action == "new" else "series")
        if action == "description":
            return screen(
                chat,
                mid,
                "<b>Описание по умолчанию</b>\n\n"
                + visible(cfg["template"])
                + "\n\n<i>Для своего описания напиши его со второй строки подписи к ролику. Видео в очереди сохранят свой текст.</i>",
                [[button("Изменить шаблон", "editdesc")], [button("‹ YouTube", "home")]],
            )
        if action == "editdesc":
            tg._waiting[chat] = "yt_description"
            return screen(
                chat,
                mid,
                "Пришли новое описание одним сообщением до 1200 символов. Добавлю #Shorts, если его нет.",
            )
        if action == "slots":
            tg._waiting[chat] = "yt_slots"
            return screen(
                chat,
                mid,
                "<b>Один ролик в день · мск</b>\n\n"
                + schedule_text(cfg)
                + "\n\nПришли одно время на всю неделю или семь значений с понедельника по воскресенье.\n"
                + "<code>"
                + queue.WEEK.replace("|", " ")
                + "</code>\n\n"
                "Уже назначенные даты сохранятся.",
            )
        if action in ("pause", "resume"):
            with queue.database() as c:
                c.execute("UPDATE yt_settings SET paused=? WHERE owner=?", (int(action == "pause"), chat))
            return home(
                chat, mid, "Отправка начатого ролика может завершиться." if action == "pause" else ""
            )
        if action == "drop":
            with queue.database() as c:
                c.execute(
                    "UPDATE yt_jobs SET state='cancelled',file_id=NULL WHERE owner=? AND channel=? AND id=? AND state='queued'",
                    (chat, cfg["channel"], arg),
                )
            return jobs(chat, mid, cfg, 0)
        if action == "jobs" and re.fullmatch("[0-9]{1,6}", arg):
            return jobs(chat, mid, cfg, int(arg))
        draft = _drafts.get(chat)
        if (
            not draft
            or draft["nonce"] != arg
            or draft["expires"] < time.time()
            or not draft["items"]
            or draft["channel"] != cfg["channel"]
            or draft["ca"] != cfg["ca"]
        ):
            return screen(chat, mid, "Эта кнопка устарела. Используй последнее сообщение или /youtube.")
        if re.fullmatch("desc[0-9]", action):
            i = int(action[-1])
            n = len(draft["items"])
            if i >= n:
                return
            item = draft["items"][i]
            nav = []
            if i:
                nav.append(button("‹ Назад", f"desc{i - 1}:{arg}"))
            if i + 1 < n:
                nav.append(button("Далее ›", f"desc{i + 1}:{arg}"))
            return screen(
                chat,
                mid,
                f"<b>Описание · {i + 1} из {n}</b>\n{escape(item['title'])}\n\n"
                + visible(item["description"]),
                ([nav] if nav else []) + [[button("‹ К расписанию", "review:" + arg)]],
            )
        if action == "undo":
            draft["items"].pop()
            draft.pop("times", None)
            draft["nonce"] = secrets.token_hex(6)
            remember(chat, draft)
            return collect(chat, draft)
        if draft["mode"] == "series" and len(draft["items"]) != 10:
            return collect(chat, draft)
        if action in yt.PRIVACY:
            draft["privacy"] = action
        if action == "confirm" and "times" in draft:
            queue.enqueue(chat, draft)
            return home(
                chat,
                mid,
                f"✓ Запланировано · {len(draft['items'])}\nПервый ролик · {queue.stamp(draft['times'][0])} мск",
            )
        return review(chat, mid, cfg, draft)
    except yt.Issue as exc:
        screen(chat, mid, queue.ERRORS[str(exc)])
