"""Offline Shorts integration. No network or personal data."""

import datetime as dt
import json
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from pinbot import db, scheduler, shorts
from pinbot import shorts_queue as queue
from pinbot import telegram_bot as tg
from pinbot import youtube_api as yt

CID = "UC" + "x" * 22
VID = "abcdefghijk"
LINK = {"uid": "jarvis-test", "ca": "ca-test", "name": "A & B", "channel": CID}
MEDIA = {
    "file_id": "file-one",
    "file_unique_id": "unique1",
    "width": 720,
    "height": 1280,
    "file_size": 10,
    "duration": 15,
}


@pytest.fixture
def bot(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setenv("TG_CLAIM_CODE", "test")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "offline")
    db.set_state("tg_owner", json.dumps({"id": "42", "code": "test"}))
    db.set_state("tg_shared_workspace", "42")
    db.set_state("tg_me", "AI_helppbot")
    db.set_state("tg_secondary_menu", "ready")
    for mod, attr in [
        (tg, "_waiting"),
        (tg, "_pending"),
        (tg.crm, "forms"),
        (shorts, "_drafts"),
        (shorts, "_links"),
        (tg.video_upload, "_drafts"),
        (tg.soul_video, "_pending"),
    ]:
        monkeypatch.setattr(mod, attr, {})
    out = []

    def api(method, **kw):
        if method == "answerCallbackQuery":
            return True
        assert method in ("sendMessage", "editMessageText")
        assert len(kw["text"]) <= 3900
        out.append(kw)

    monkeypatch.setattr(tg, "_call", api)
    monkeypatch.setattr(queue, "dry_run", lambda: False)
    monkeypatch.setattr(yt, "client", Mock(return_value=Mock()))
    monkeypatch.setattr(yt, "inspect", Mock())
    monkeypatch.setattr(yt, "upload_file", Mock(return_value={"s3key": "file"}))
    monkeypatch.setattr(yt, "upload", Mock(return_value=VID))
    monkeypatch.setattr(yt, "visibility", Mock(return_value="private"))
    monkeypatch.setattr(yt, "channel", Mock(return_value=(CID, "A & B")))
    monkeypatch.setattr(tg.soul_video, "download", Mock(return_value=b"movie"))
    return out


def say(text="", uid=42, **kw):
    tg.handle(
        {"message": {"chat": {"type": "private", "id": uid}, "from": {"id": uid}, "text": text, **kw}}
    )


def click(action, uid=42):
    tg.handle(
        {
            "callback_query": {
                "data": "yt:" + action,
                "id": "cb",
                "from": {"id": uid},
                "message": {"chat": {"id": uid, "type": "private"}, "message_id": 12},
            }
        }
    )


def key(bot, action):
    return next(
        b["callback_data"][3:]
        for row in bot[-1]["reply_markup"]["inline_keyboard"]
        for b in row
        if b.get("callback_data", "").startswith("yt:" + action + ":")
    )


def bind():
    queue.settings("42")
    with queue.database() as c:
        c.execute("UPDATE yt_settings SET pending_uid=?", (LINK["uid"],))
    queue.bind("42", LINK)


def add(bot, media=MEDIA):
    click("new")
    say(video=media, caption="Утро 🌞\nМой тест")
    click(key(bot, "review"))
    click(key(bot, "confirm"))


def rows():
    with queue.database() as c:
        return [dict(r) for r in c.execute("SELECT * FROM yt_jobs ORDER BY due")]


def due(*, next_day=False):
    with queue.database() as c:
        if next_day:
            c.execute(
                "UPDATE yt_jobs SET due=due-86400,changed=changed-86400 WHERE state IN ('done','uncertain')"
            )
        c.execute("UPDATE yt_jobs SET due=? WHERE state='queued'", (int(time.time()),))


def test_link_and_access(bot, monkeypatch):
    monkeypatch.setattr(
        shorts, "threading", SimpleNamespace(Thread=lambda target, daemon: SimpleNamespace(start=target))
    )
    monkeypatch.setattr(yt, "authorize", Mock(return_value="https://connect.composio.dev/link"))
    monkeypatch.setattr(yt, "discover", lambda uid: dict(LINK, uid=uid))
    for uid in (66, int(tg.SECONDARY_ID)):
        click("auth", uid)
        click("new", uid)
    assert not bot and not yt.authorize.called
    say("/youtube")
    assert "Подключи" in bot[-1]["text"]
    click("auth")
    assert bot[-1]["reply_markup"]["inline_keyboard"][0][0]["url"].endswith("/link")
    click("check")
    assert not queue.status("42")["connected"] and "A &amp; B" in bot[-1]["text"]
    confirm = key(bot, "bind")
    click("bind:bad")
    assert not queue.status("42")["connected"]
    click(confirm)
    assert queue.status("42")["connected"] and "Пн 20:00" in bot[-1]["text"]
    assert LINK["ca"] not in json.dumps(queue.status("42"))


def test_preview_nonce_cancel_and_schedule(bot):
    bind()
    click("slots")
    say("26:00")
    assert tg._waiting["42"] == "yt_slots"
    say("21:30, 09:00 09:00")
    assert tg._waiting["42"] == "yt_slots"
    say("21:30")
    assert queue.settings("42")["slots"] == "|".join(["21:30"] * 7)
    click("new")
    for change in (
        {"width": 2000},
        {"duration": 181},
        {"file_size": yt.LIMIT + 1},
        {"mime_type": "video/webm"},
    ):
        say(video=dict(MEDIA, **change))
        assert not shorts._drafts["42"]["items"]
    say(video=MEDIA, caption="Утро & кофе\nВторая строка")
    say(video=MEDIA)
    assert "уже" in bot[-1]["text"]
    say(document=dict(MEDIA, mime_type="video/mp4", file_unique_id="unique2"))
    click(key(bot, "review"))
    assert "Только я" in bot[-1]["text"] and "Утро &amp; кофе" in bot[-1]["text"]
    stale = key(bot, "confirm")
    click(key(bot, "public"))
    current = key(bot, "confirm")
    click(stale)
    assert not rows()
    click(current)
    click(current)
    first, second = rows()
    assert first["privacy"] == "public" and first["description"] == "Вторая строка\n\n#Shorts"
    assert first["due"] < second["due"] and not yt.upload.called
    click("jobs:0")
    click("drop:" + first["id"])
    assert rows()[0]["state"] == "cancelled"
    click("new")
    say("/youtube")
    assert "42" not in shorts._drafts


def test_send_pause_and_dedupe(bot, monkeypatch):
    bind()
    add(bot)
    queue.tick()
    assert not yt.upload.called
    due()
    click("pause")
    queue.tick()
    assert not yt.upload.called
    click("resume")
    monkeypatch.setattr(queue, "dry_run", lambda: True)
    queue.tick()
    assert not yt.upload.called
    monkeypatch.setattr(queue, "dry_run", lambda: False)
    queue.tick()
    queue.tick()
    assert rows()[0]["state"] == "done" and rows()[0]["video"] == VID and rows()[0]["file_id"] is None
    assert "youtu.be/" + VID in bot[-1]["text"]
    add(bot, dict(MEDIA, file_unique_id="different"))
    due()
    queue.tick()
    assert rows()[-1]["state"] == "queued" and rows()[-1]["due"] > time.time()
    due(next_day=True)
    queue.tick()
    assert (
        yt.upload.call_count == yt.upload_file.call_count == 1
        and queue.status("42")["error"] == "duplicate"
    )


def test_recover_timeout_and_channel_change(bot):
    bind()
    add(bot)
    due()
    yt.upload.side_effect = TimeoutError("do not expose")
    queue.tick()
    queue.tick()
    assert rows()[0]["state"] == "uncertain" and yt.upload.call_count == 1
    assert "do not expose" not in bot[-1]["text"]
    add(bot, dict(MEDIA, file_unique_id="second"))
    due(next_day=True)
    yt.channel.return_value = ("wrong", "Another")
    queue.tick()
    assert yt.upload.call_count == 1 and yt.upload_file.call_count == 1
    assert any(r["reason"] == "channel" for r in rows())


def test_recovery(bot):
    bind()
    add(bot)
    with queue.database() as c:
        c.execute("UPDATE yt_jobs SET due=0")
    queue.tick()
    assert rows()[0]["due"] > time.time() and not yt.upload.called
    due()
    assert "job" in queue._claim("42", int(time.time()))
    assert not queue._claim("42", int(time.time()))
    with queue.database() as c:
        c.execute("UPDATE yt_jobs SET changed=0,state='sending'")
    queue.tick()
    assert rows()[0]["state"] == "uncertain" and not yt.upload.called


def test_schema_and_provider(monkeypatch):
    api = Mock()
    monkeypatch.setattr(yt, "client", lambda: api)
    api.toolkits.authorize.return_value.redirect_url = "https://composio.dev.untrusted.example/"
    with pytest.raises(yt.Issue):
        yt.authorize("user")
    api.connected_accounts.list.return_value.items = [
        SimpleNamespace(id="ca-test", user_id=LINK["uid"], status="ACTIVE")
    ]
    api.tools.execute.side_effect = [
        {"successful": True, "data": {"items": [{"id": CID, "snippet": {"title": "A & B"}}]}},
        {"successful": True, "data": json.dumps({"response_data": {"id": VID}})},
        {
            "successful": True,
            "data": {
                "items": [
                    {"id": VID, "snippet": {"channelId": CID}, "status": {"privacyStatus": "public"}}
                ]
            },
        },
    ]
    assert yt.discover(LINK["uid"]) == LINK
    job = {"title": "Video", "description": "#Shorts", "privacy": "public"}
    assert yt.upload(api, LINK, job, {"s3key": "file"}) == VID
    args, kwargs = api.tools.execute.call_args
    assert args[0] == "YOUTUBE_UPLOAD_VIDEO" and args[1]["privacyStatus"] == "public"
    assert kwargs["connected_account_id"] == LINK["ca"] and kwargs["user_id"] == LINK["uid"]
    assert yt.visibility(api, LINK, VID) == "public"


def test_sdk_upload(tmp_path, monkeypatch):
    files = pytest.importorskip("composio.core.models._files")
    monkeypatch.setattr(files, "upload", Mock())
    api = Mock()
    api._client.files.create_presigned_url.return_value = SimpleNamespace(
        new_presigned_url="https://example.test", key="offline"
    )
    path = tmp_path / "short.mp4"
    path.write_bytes(b"offline")
    assert yt.upload_file(api, path) == {"name": "short.mp4", "s3key": "offline", "mimetype": "video/mp4"}
    files.upload.assert_called_once()


def test_job(monkeypatch):
    monkeypatch.setattr(scheduler, "load_config", lambda: {"accounts": []})
    job = scheduler.build().get_job("youtube_shorts")
    assert job.func == queue.tick and job.max_instances == 1


@pytest.mark.parametrize("size", ["108x192", "108x108", "192x108"])
def test_real_mp4(tmp_path, size):
    import subprocess

    path = tmp_path / "short.mp4"
    subprocess.run(
        [
            yt.motion.decoder(),
            "-nostdin",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"color=black:s={size}:d=0.3",
            "-threads",
            "1",
            "-c:v",
            "mpeg4",
            str(path),
        ],
        check=True,
    )
    if size == "192x108":
        with pytest.raises(yt.Issue, match="format"):
            yt.inspect(path)
    else:
        yt.inspect(path)


def test_changed_channel_and_paused_while_preparing(bot):
    bind()
    add(bot)
    with queue.database() as c:
        c.execute("UPDATE yt_settings SET pending_uid='new'")
    with pytest.raises(yt.Issue, match="active"):
        queue.bind("42", dict(LINK, uid="new", channel="UC" + "y" * 22))
    due()
    yt.inspect.side_effect = lambda path: click("pause")
    queue.tick()
    assert rows()[0]["state"] == "queued" and not yt.upload_file.called and not yt.upload.called
    click("resume")
    yt.inspect.side_effect = None
    yt.upload_file.side_effect = lambda *a: click("pause") or {"s3key": "file"}
    queue.tick()
    assert rows()[0]["state"] == "queued" and not yt.upload.called


def test_caption_and_route_change(bot, monkeypatch):
    monkeypatch.setattr(tg, "_accounts", list)
    bind()
    click("new")
    say(video=MEDIA)
    click(key(bot, "review"))
    old = key(bot, "confirm")
    say(video=dict(MEDIA, file_unique_id="next"))
    click(old)
    assert not rows()
    say("/upload")
    assert not shorts._drafts
    click(old)
    assert not rows()


def test_week_migration_and_order(bot):
    bind()
    with queue.database() as c:
        c.execute("UPDATE yt_settings SET slots='12:00'")
    assert queue.status("42")["connected"] and queue.status("42")["daily_limit"] == 1
    cfg = queue.settings("42")
    assert cfg["slots"] == queue.WEEK and cfg["ca"] == LINK["ca"]
    monday = dt.date(2027, 1, 4)
    now = queue.crm.stamp(monday, 19, 58)
    with queue.database() as c:
        times = queue.plan(c, cfg, 8, now)
        assert times == [
            queue.crm.stamp(monday + dt.timedelta(days=i), hour)
            for i, hour in enumerate([20, 19, 20, 19, 18, 19, 19, 20])
        ]
        assert queue.plan(c, cfg, 1, times[0] + 1) == times[1:2]
    click("slots")
    say("15:00 15:30 17:00 18:00 17:00 19:00 20:00")
    assert queue.settings("42")["slots"] == "15:00|15:30|17:00|18:00|17:00|19:00|20:00"


def test_changing_schedule_preserves_one_per_day(bot, monkeypatch):
    monday = dt.date(2027, 1, 4)
    fake = SimpleNamespace(time=lambda: queue.crm.stamp(monday, 12))
    monkeypatch.setattr(queue, "time", fake)
    monkeypatch.setattr(shorts, "time", fake)
    bind()
    add(bot)
    click("slots")
    say("21:00")
    add(bot, dict(MEDIA, file_unique_id="other"))
    assert [r["due"] for r in rows()] == [
        queue.crm.stamp(monday, 20),
        queue.crm.stamp(monday + dt.timedelta(days=1), 21),
    ]


@pytest.mark.parametrize("title", ["", "Моя фотосессия"])
def test_default_description_sent_to_provider(bot, title):
    bind()
    click("new")
    say(video=MEDIA, caption=title)
    click(key(bot, "review"))
    assert "@soulneuro_ai" in bot[-1]["text"] and "Как повторить" in bot[-1]["text"]
    click(key(bot, "confirm"))
    assert rows()[0]["description"] == queue.DEFAULT_DESCRIPTION
    due()
    queue.tick()
    assert yt.upload.call_args.args[2]["description"] == queue.DEFAULT_DESCRIPTION


def test_description_editor_and_batch_preview(bot):
    bind()
    click("description")
    click("editdesc")
    say("<bad>")
    assert tg._waiting["42"] == "yt_description"
    say("Переходи в @soulneuro_ai & пробуй #SHORTS")
    click("new")
    say(video=MEDIA)
    say(video=dict(MEDIA, file_unique_id="next"), caption="Видео\nСвой текст")
    click(key(bot, "review"))
    click(key(bot, "desc0"))
    assert "&amp;" in bot[-1]["text"]
    click(key(bot, "desc1"))
    assert "Свой текст" in bot[-1]["text"]
    click(key(bot, "review"))
    click(key(bot, "confirm"))
    click("editdesc")
    say("Будущий шаблон")
    assert queue.settings("42")["template"] == "Будущий шаблон\n\n#Shorts"
    assert [r["description"] for r in rows()] == [
        "Переходи в @soulneuro_ai & пробуй #SHORTS",
        "Свой текст\n\n#Shorts",
    ]


def demo_batch(monkeypatch):
    pairs = [[f"Заголовок {i}", f"Текст {i} 🤍 #shorts"] for i in range(1, 11)]
    monkeypatch.setattr(
        shorts.shorts_series, "open_series", lambda code: pairs if code == "test" else None
    )
    return pairs


@pytest.mark.parametrize("reply", [False, True])
def test_private_series(bot, monkeypatch, reply):
    bind()
    pairs = demo_batch(monkeypatch)
    say("/start yt10_test", uid=int(tg.SECONDARY_ID))
    assert not shorts._drafts
    say("/start yt10_test")
    assert pairs[0][0] in bot[-1]["text"]
    for i in range(10):
        vid = dict(MEDIA, file_id=f"file-{i}", file_unique_id=f"unique-{i}")
        if reply:
            say("+", reply_to_message={"from": {"id": 42}, "chat": {"id": 42}, "video": vid})
        else:
            say(video=vid, forward_origin={"type": "user"}, caption="Unrelated caption")
        assert queue.status("42")["drafts"] == {"series": i + 1}
        if i == 3:
            shorts.clear("42")
            say("/soul10")
            assert pairs[4][0] in bot[-1]["text"]
            say(video=vid)
            assert "уже" in bot[-1]["text"]
    assert pairs[-1][0] in bot[-1]["text"] and not rows()
    click(key(bot, "desc0"))
    for i in range(1, 10):
        click(key(bot, f"desc{i}"))
        assert pairs[i][1] in bot[-1]["text"]
    click(key(bot, "review"))
    click(key(bot, "public"))
    click(key(bot, "confirm"))
    assert [r["privacy"] for r in rows()] == ["public"] * 10
    assert [[r["title"], r["description"]] for r in rows()] == pairs
    assert [r["file_id"] for r in rows()] == [f"file-{i}" for i in range(10)]
    assert len(queue.status("42")["next_msk"]) == 10 and not queue.status("42")["drafts"]
    assert not yt.upload.called


def test_series_boundaries(bot, monkeypatch):
    bind()
    say("/start yt10_" + "A" * 43)
    assert not shorts._drafts
    demo_batch(monkeypatch)
    say("/start yt10_test")
    say("+", reply_to_message={"from": {"id": 66}, "chat": {"id": 42}, "video": MEDIA})
    assert not shorts._drafts["42"]["items"]
    say(video=MEDIA)
    draft = shorts._drafts["42"]
    click("confirm:" + draft["nonce"])
    assert not rows()
    say("/youtube")
    click("new")
    assert not shorts._drafts["42"]["items"]
    say("/soul10")
    assert len(shorts._drafts["42"]["items"]) == 1
    with queue.database() as c:
        c.execute("UPDATE yt_drafts SET expires=0")
    shorts.clear("42")
    say("/soul10")
    assert not shorts._drafts and not rows()


def test_normal_reopen(bot):
    bind()
    click("new")
    say(video=MEDIA, caption="Текст")
    old = key(bot, "review")
    shorts.clear("42")
    click("new")
    assert len(shorts._drafts["42"]["items"]) == 1
    click(old)
    assert "устарела" in bot[-1]["text"]
