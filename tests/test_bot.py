import json, os, pathlib, shutil, tempfile
if "PINBOT_HOME" not in os.environ:
    os.environ["PINBOT_HOME"] = tempfile.mkdtemp()
    shutil.copy(pathlib.Path(__file__).resolve().parent.parent / "config.example.yaml", os.environ["PINBOT_HOME"])

from pinbot import db, telegram_bot as tg
from pinbot.settings import load_config


def test_bot_owner_lock_and_commands(monkeypatch):
    sent = []
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "1:x")
    monkeypatch.setenv("TG_CLAIM_CODE", "abc123")
    monkeypatch.setattr(tg, "_call", lambda method, **p: sent.append((method, p)) or {})
    db.set_state("tg_owner", "")
    msg = lambda chat, text: {"message": {"chat": {"id": chat, "type": "private"}, "text": text}}
    tg.handle(msg(5, "/start wrong")); tg.handle(msg(5, tg.B_PAUSE))
    assert len(sent) == 2 and "TG_CLAIM_CODE" in sent[0][1]["text"]  # not linked: asked for the code
    assert db.get_state("paused") != "1"  # and cannot control anything
    tg.handle(msg(7, "/start abc123")); assert tg.owner() == "7"
    n = len(sent); tg.handle(msg(5, "/start abc123")); assert tg.owner() == "7" and len(sent) == n  # claimed once, strangers ignored
    tg.handle(msg(7, tg.B_PAUSE)); assert db.get_state("paused") == "1"
    tg.handle(msg(7, tg.B_RESUME)); assert db.get_state("paused") == "0"
    tg.handle(msg(7, tg.B_LIMIT)); tg.handle(msg(7, "42"))
    acc = load_config()["accounts"][0]
    assert acc["limit_override"] == 42
    tg.handle(msg(7, tg.B_AB))
    ab = load_config()["accounts"][0]["ab_test"]
    assert db.get_state("ab_hook") in ("0", "1") and ("h1" in ab) == (db.get_state("ab_hook") == "1")
    db.set_state("accounts_extra", json.dumps([{"id": "second", "composio_account": "pinbot-second", "max_per_day": 15}]))
    accs = {a["id"]: a for a in load_config()["accounts"]}
    assert accs["second"]["max_per_day"] == 15 and accs["second"]["composio_account"] == "pinbot-second"
    from pinbot import pipeline
    with db.conn() as c:
        c.execute("INSERT INTO photos(channel,post_id,url,caption,path,fetched_at,prompt) VALUES('other','o/1','u','c','p',0,'x')")
        assert pipeline._pick_photo(c, "second", channels=["nochan"]) is None
        assert pipeline._pick_photo(c, "second", channels=["other"])["post_id"] == "o/1"
    monkeypatch.setenv("TG_CLAIM_CODE", "new")
    assert tg.owner() == ""  # a new claim code resets the owner
    for k in ("limit:" + acc["id"], "ab_hook", "accounts_extra", "paused"):
        db.set_state(k, "")


def test_repins(monkeypatch):
    import datetime as dt, zoneinfo
    from pinbot import repins, composio_publisher as cp
    assert repins.feed_url("someuser") == "https://www.pinterest.com/someuser/feed.rss"
    assert repins.feed_url("https://ru.pinterest.com/someuser/neuro/") == "https://www.pinterest.com/someuser/neuro.rss"
    xml = "<item><link>https://www.pinterest.com/pin/1234567890/</link></item><guid>https://ru.pinterest.com/pin/1234567890/</guid>"
    assert repins.parse_feed(xml) == ["1234567890"]
    calls = []
    monkeypatch.setattr(cp, "board_id", lambda acc: "B1")
    monkeypatch.setattr(cp, "_run", lambda acc, slug, args: calls.append((slug, args)) or {})
    with db.conn() as c:
        repins._table(c)
        c.execute("INSERT OR IGNORE INTO repin_pool VALUES('555000111','x',0)")
    cfg = {"accounts": [{"id": "a1", "window": ["00:00", "23:59"]}], "repins": {"cross_save": True}}
    r = repins.save_one(cfg["accounts"][0], cfg)
    assert r["status"] == "saved" and calls == [("PINTEREST_SAVE_PIN", {"pin_id": "555000111", "board_id": "B1"})]
    assert repins.save_one(cfg["accounts"][0], cfg)["status"] == "no_pins_to_save"  # never saves a pin twice
    assert repins.today("a1") == (1, 0)


def test_related_sources():
    from pinbot import repins
    html = '{"board":{"id":"1","url":"/annaai/neuro-portraits/","name":"x"},"pinner":{"id":"2","username":"annaai"}}'
    class H:
        def get(self, url):
            return type("R", (), {"text": html})()
    assert repins.related_sources(H(), "123") == ["annaai/neuro-portraits", "annaai"]


def test_night_window():
    import datetime as dt, zoneinfo
    from pinbot import pipeline
    tz = zoneinfo.ZoneInfo("Europe/Moscow")
    acc = {"id": "n1", "max_per_day": 100, "window": ["08:00", "23:59"],
           "night": {"window": ["00:00", "07:59"], "per_night": 18}}
    assert pipeline.is_due(acc, dt.datetime(2026, 12, 19, 0, 5, tzinfo=tz))
    assert pipeline.is_due(acc, dt.datetime(2026, 12, 19, 9, 0, tzinfo=tz))
    assert not pipeline.is_due({**acc, "night": {}}, dt.datetime(2026, 12, 19, 3, 0, tzinfo=tz))


def test_videos(monkeypatch):
    from pinbot import videos
    assert videos.channel_name("https://t.me/s/neuro_vids") == "neuro_vids"
    assert videos.channel_name("@neuro_vids") == "neuro_vids" and videos.channel_name("t.me/neuro_vids/55") == "neuro_vids"
    html = '''<div class="tgme_widget_message" data-post="neuro_vids/10"><div class="tgme_widget_message_text">Тренд</div>
      <div class="tgme_widget_message_video_player"><video src="https://cdn/v10.mp4"></video>
      <time class="message_video_duration">0:15</time></div><span class="tgme_widget_message_views">12.3K</span></div>
      <div class="tgme_widget_message" data-post="neuro_vids/11"><div class="tgme_widget_message_text">фото</div></div>
      <div class="tgme_widget_message" data-post="neuro_vids/12"><video src="https://cdn/v12.mp4"></video></div>'''
    v = videos.parse_videos(html)
    assert [x["post"] for x in v] == ["neuro_vids/10", "neuro_vids/12"] and v[0]["views"] == "12.3K" and v[0]["duration"] == "0:15"
    sent = []
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "1:x")
    from pinbot import telegram_bot as tg
    monkeypatch.setattr(tg, "_call", lambda m, **p: sent.append((m, p)) or {})
    monkeypatch.setattr(videos.time, "sleep", lambda s: None)
    class R: text = html
    monkeypatch.setattr(videos.httpx.Client, "get", lambda self, url: R())
    db.set_state("video_group", "-100"); videos.set_channels(["neuro_vids"])
    assert videos.check(first_run_send=1) == 1 and sent[0][0] == "sendVideo" and sent[0][1]["video"] == "https://cdn/v12.mp4"
    assert videos.check() == 0  # nothing new
    db.set_state("video_group", ""); videos.set_channels([])


def test_video_pin(monkeypatch, tmp_path):
    from pinbot import video_pins, composio_publisher as cp
    calls = []
    def run(acc, slug, args):
        calls.append(slug)
        if slug == "PINTEREST_REGISTER_MEDIA":
            return {"data": {"media_id": "m1", "upload_url": "https://up", "upload_parameters": {"key": "k"}}}
        if slug == "PINTEREST_GET_MEDIA":
            return {"status": "succeeded"}
        return {"id": "pin9"}
    monkeypatch.setattr(cp, "_run", run)
    monkeypatch.setattr(cp, "board_id", lambda acc: "B1")
    monkeypatch.setattr(video_pins.httpx, "post", lambda *a, **k: type("R", (), {"status_code": 204, "text": ""})())
    f = tmp_path / "v.mp4"; f.write_bytes(b"0" * 10)
    assert video_pins.publish({"id": "a1", "link": "https://t.me/x"}, f, "") == "pin9"
    assert calls == ["PINTEREST_REGISTER_MEDIA", "PINTEREST_GET_MEDIA", "PINTEREST_CREATE_PIN"]


def test_cooldown_blocks_posting():
    import datetime as dt, time as _t, zoneinfo
    from pinbot import pipeline
    acc = {"id": "cd1", "max_per_day": 100, "window": ["00:00", "23:59"]}
    now = dt.datetime(2026, 12, 20, 12, 0, tzinfo=zoneinfo.ZoneInfo("Europe/Moscow"))
    assert pipeline.is_due(acc, now)
    db.set_state("cooldown:cd1", _t.time() + 3600)
    assert not pipeline.is_due(acc, now)
    db.set_state("cooldown:cd1", 0)


def test_hard_cap_ramp():
    import datetime as dt
    from pinbot import pipeline
    acc = {"id": "hc1", "hard_cap": {"start": 30, "from": "2026-12-20", "hold_days": 7, "step": 10, "every_days": 3, "max": 100}}
    d = lambda s: dt.date.fromisoformat(s)
    assert pipeline.hard_cap(acc, d("2026-12-20")) == 30 and pipeline.hard_cap(acc, d("2026-12-26")) == 30
    assert pipeline.hard_cap(acc, d("2026-12-27")) == 40 and pipeline.hard_cap(acc, d("2026-12-30")) == 50
    assert pipeline.hard_cap(acc, d("2027-03-01")) == 100
    assert pipeline.hard_cap({"id": "x", "hard_cap": 12}) == 12
