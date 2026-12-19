import json, os, pathlib, shutil, tempfile
if "PINBOT_HOME" not in os.environ:
    os.environ["PINBOT_HOME"] = tempfile.mkdtemp()
    shutil.copy(pathlib.Path(__file__).resolve().parent.parent / "config.example.yaml", os.environ["PINBOT_HOME"])

from pinbot import db, showcase, telegram_bot as tg


def test_caption_fits_dzen_and_telegram():
    prompt = "Девушка в красном пальто на заснеженной улице вечернего города. Огни гирлянд. " * 30
    cap = showcase.caption(prompt, "https://t.me/soulneuro_ai?start=s_dzen")
    first = cap.split("\n", 1)[0]
    assert len(cap) <= 1024 and len(first) <= 140 and first.endswith(".") and first.count(".") == 1
    assert "s_dzen" in cap and "нейросетью" in cap
    assert showcase.caption("", "L").endswith("L")


def test_channel_detection_and_posting(monkeypatch, tmp_path):
    sent = []
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "1:x")
    monkeypatch.setenv("TG_CLAIM_CODE", "code9")
    monkeypatch.setattr(tg, "_call", lambda method, **p: sent.append((method, p)) or {})
    db.set_state("tg_owner", json.dumps({"id": "7", "code": "code9"}))
    db.set_state("showcase_channel", "")
    upd = lambda who, status, post=True: {"my_chat_member": {
        "chat": {"id": -100123, "type": "channel", "title": "Промпты", "username": "prompts_ai"},
        "from": {"id": who}, "new_chat_member": {"status": status, "can_post_messages": post}}}
    tg.handle(upd(5, "administrator"))
    assert showcase.channel() == {}  # a stranger cannot set the channel
    tg.handle(upd(7, "administrator"))
    assert showcase.channel()["id"] == -100123 and "подключён" in sent[-1][1]["text"]
    photo = tmp_path / "p.jpg"; photo.write_bytes(b"jpg")
    with db.conn() as c:
        c.execute("INSERT INTO photos(channel,post_id,url,caption,path,fetched_at,prompt) "
                  "VALUES('alisseneuro','sc/1','u','c',?,0,'Портрет у моря на закате')", (str(photo),))
    posted = []
    real = showcase.settings
    monkeypatch.setattr(showcase, "settings", lambda: {**real(), "sources": ["alisseneuro"]})
    monkeypatch.setattr(showcase, "_send_photo", lambda ch, path, text: posted.append((ch, text)) or "55")
    monkeypatch.setattr(showcase, "dry_run", lambda: False)
    db.set_state("showcase_on", "0")
    assert showcase.post_once()["status"] == "off"  # switched off in the bot
    tg.handle({"callback_query": {"id": "q", "from": {"id": 7}, "data": "showcase:test"}})
    assert posted and posted[0][0] == -100123 and "Опубликован" in sent[-1][1]["text"].replace("опубликован", "Опубликован")
    assert showcase.post_once(force=True)["status"] == "no_new_photos"  # never the same photo twice
    from pinbot import stats
    assert all(r["account_id"] != showcase.ACCOUNT for r in stats.rows())  # not counted as Pinterest pins
    tg.handle(upd(7, "left"))
    assert showcase.channel() == {}
    for k in ("showcase_on", "showcase_channel", "tg_owner"):
        db.set_state(k, "")
