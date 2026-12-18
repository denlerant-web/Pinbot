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
