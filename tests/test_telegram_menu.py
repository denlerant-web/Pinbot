"""Owner UI tests. Each case uses a private, empty SQLite database and no Telegram network."""
import datetime as dt
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from pinbot import db, telegram_bot as tg


@pytest.fixture
def bot(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setenv("TG_CLAIM_CODE","test-code")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN","offline")
    monkeypatch.setattr(tg, "_waiting", {})
    monkeypatch.setattr(tg, "_pending", {})
    monkeypatch.setattr(tg, "dry_run", lambda:False)
    monkeypatch.setattr(tg, "load_config",lambda:{"timezone":"Europe/Moscow"})
    monkeypatch.setattr(tg, "_accounts",lambda:[{"id":"anna","window":["08:00","22:00"],
                                                 "hard_cap":30,"night":{"per_night":2}}])
    db.set_state("tg_owner",json.dumps({"id":"7","code":"test-code"}))
    calls = []
    monkeypatch.setattr(tg, "_call", lambda method,**kw:calls.append((method,kw)))
    return calls


def say(text="", **kw):
    tg.handle({"message":{"chat":{"id":7,"type":"private"},"text":text,**kw}})


def click(data,who=7,kind="private"):
    tg.handle({"callback_query":{"from":{"id":who},"id":"a","message":{"chat":{"id":who,"type":kind}},
                                 "data":data}})


def test_claim_must_match(bot):
    db.set_state("tg_owner","")
    say("text test-code extra")
    assert not tg.owner()
    say("/start test-code")
    assert tg.owner()=="7"
    say("/pause", **{"from":{"id":9}})
    assert db.get_state("paused") is None


def test_menu_and_pause(bot):
    say("/start")
    assert "Джарвис" in bot[-1][1]["text"]
    click("ui:pinterest")
    assert "anna" in bot[-1][1]["text"]
    say("/pause")
    keys=[[b["text"] for b in row] for row in bot[-1][1]["reply_markup"]["inline_keyboard"]]
    assert tg.B_RESUME in keys[1] and tg.B_PAUSE not in keys[1]
    say(tg.B_PLAN)
    assert "08:00" in bot[-1][1]["text"]
    say("/resume")
    assert tg.B_PAUSE in [b["text"] for b in bot[-1][1]["reply_markup"]["inline_keyboard"][1]]


def test_retry_limit_cap_cancel(bot):
    say("/limit")
    say("abc")
    assert tg._waiting["7"]=="limit"
    say("80")
    assert db.get_state("limit:anna")=="80" and "30" in bot[-1][1]["text"]
    assert "ночью" in bot[-1][1]["text"]
    say("/videos")
    say("/cancel")
    say("another_channel")
    assert not db.get_state("video_channels")
    say("/limit")
    say("/start")
    say("10")
    assert db.get_state("limit:anna")=="80"


def test_callback_authorization(bot):
    click("ui:limit",9)
    click("ui:limit",kind="group")
    assert not tg._waiting
    click("ui:limit")
    assert tg._waiting=={"7":"limit"}


def test_pinterest_requires_specific_account(bot,monkeypatch):
    from pinbot import composio_publisher as cp
    accounts=SimpleNamespace(list=lambda **k:SimpleNamespace(items=[SimpleNamespace(user_id="pinbot-other")]))
    monkeypatch.setattr(cp,"client",lambda:SimpleNamespace(connected_accounts=accounts))
    click("ready:bob")
    assert not db.get_state("accounts_extra")


def test_time_format_and_null_photo(bot):
    ts=dt.datetime(2025,5,4,22,17,tzinfo=dt.timezone.utc).timestamp()
    db.set_state("stats_updated",ts)
    with db.conn() as c:
        c.execute("INSERT INTO posts(account_id,photo_id,status,created_at) VALUES('anna',NULL,'posted',?)",(ts,))
        c.execute("INSERT INTO photos(channel,post_id) VALUES('chan','x/1')")
    text=tg.stats_text()
    assert "05.05 в 01:17" in text
    assert "Фото в запасе  1" in text


def test_video_confirmation_once(bot,monkeypatch):
    worker=Mock()
    monkeypatch.setattr(tg.threading,"Thread",worker)
    say(video={"file_id":"1"})
    button=bot[-1][1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    click(button,9)
    assert not worker.called
    click(button)
    click(button)
    worker.return_value.start.assert_called_once()


def test_video_cancel_and_dry_run(bot,monkeypatch):
    worker=Mock()
    monkeypatch.setattr(tg.threading,"Thread",worker)
    say(video={"file_id":"1"})
    buttons=bot[-1][1]["reply_markup"]["inline_keyboard"][0]
    click(buttons[1]["callback_data"])
    click(buttons[0]["callback_data"])
    monkeypatch.setattr(tg,"dry_run",lambda:True)
    say(video={"file_id":"2"})
    assert not worker.called and not tg._pending


def test_no_stale_errors_after_video_success(bot,monkeypatch):
    monkeypatch.setenv("ADMIN_SECRET","unit-test-local-only-not-a-real-secret")
    from pinbot.server import _video_status
    for name,pin in (("x","1234"),("y","error")):
        db.set_state(f"video_done:{name}:a",pin)
        db.set_state(f"video_err:{name}:a","failed")
    items=_video_status()
    assert "video_err:x:a" not in items and items["video_err:y:a"]=="failed"
    assert db.get_state("video_err:x:a")=="failed"


def test_long_messages_and_diagnostics(bot):
    tg.send("а"*5100,"7")
    assert "".join(p["text"] for _,p in bot)=="а"*5100
    assert "test-code" not in str(tg.diagnostics())


def test_recent_only_posted_and_numeric_links(bot):
    with db.conn() as c:
        for i, status in enumerate(["posted","error","posted"]):
            c.execute("INSERT INTO posts(account_id,status,pin_id,title,created_at) VALUES('anna',?,?,?,?)",
                      (status, str(i+10), f"title {i}", 100+i))
    say(tg.B_POSTS)
    reply = bot[-1][1]
    assert "title 1" not in reply["text"]
    assert 'href="https://www.pinterest.com/pin/12/"' in reply["text"]
    assert reply["parse_mode"] == "HTML"


def test_video_channels_distinct(bot):
    say(tg.B_VIDEO)
    say("@Sample @sample")
    assert json.loads(db.get_state("video_channels")) == ["Sample"]
    say(tg.B_VIDEO)
    say("-sample")
    assert json.loads(db.get_state("video_channels")) == []


def test_section_navigation_edits_one_message(bot,monkeypatch):
    monkeypatch.setenv("PUBLIC_BASE_URL","https://example.org")
    say("/menu")
    for action, target in [("ui:pinterest","ui:settings"),("ui:settings","ui:limit"),
                           ("ui:home","crm:home"),("crm:home","tab=partners"),
                           ("ui:home","ui:trends"),("ui:trends","tab=saved")]:
        tg.handle({"callback_query":{"from":{"id":7},"id":"a",
                   "message":{"chat":{"id":7,"type":"private"},"message_id":37},"data":action}})
        method, body = bot[-1]
        assert method=="editMessageText" and body["message_id"]==37
        assert target in str(body["reply_markup"])
    assert db.get_state("paused") is None



def test_render_html_without_dynamic_tags(bot,monkeypatch):
    monkeypatch.setattr(tg,"_accounts",lambda:[{"id":"a&b","window":["09:00","21:00"]}])
    for cmd in ("/pinterest","/stats","/schedule"):
        say(cmd)
        assert bot[-1][1]["parse_mode"]=="HTML"
        assert "a&amp;b" in bot[-1][1]["text"]
    with db.conn() as c:
        c.execute("INSERT INTO posts(account_id,status,pin_id,title,created_at) VALUES('a&b','posted','123','<b> & title',150)")
    say("/posts")
    body=bot[-1][1]["text"]
    assert "&lt;b&gt; &amp; title" in body and "a&amp;b" in body
    assert "href=" in body and "123/" in body

