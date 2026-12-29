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



def _soul_key(calls, prefix):
    rows = calls[-1][1]["reply_markup"]["inline_keyboard"]
    return next(b["callback_data"] for row in rows for b in row
                if b.get("callback_data","").startswith(prefix))


def test_soul_intent_does_not_post(bot,monkeypatch):
    worker=Mock()
    monkeypatch.setattr(tg.threading,"Thread",worker)
    say(video={"file_id":"first"})
    old=_soul_key(bot,"soul:choose:")
    say(video={"file_id":"second"},caption="Seedance 2.5, девушка справа")
    choose=_soul_key(bot,"soul:choose:")
    post=_soul_key(bot,"post:")
    click(old)
    click(choose,9)
    assert tg._pending["7"][3]=="second"
    click(choose)
    photo=_soul_key(bot,"soul:photo:")
    assert not tg._pending and "Seedance" in bot[-1][1]["text"]
    click(post)
    assert not worker.called
    click(photo)
    click(photo)
    try:
        worker.return_value.start.assert_called_once()
        assert worker.call_args.kwargs["target"] is tg.soul_video.process
        assert worker.call_args.kwargs["args"][2:] == ("second","Seedance 2.5, девушка справа","photo")
    finally:
        tg.soul_video._busy.clear()


def test_soul_independent_of_pinterest(bot,monkeypatch):
    monkeypatch.setattr(tg,"dry_run",lambda:True)
    say(video={"file_id":"x"})
    click(_soul_key(bot,"soul:choose:"))
    key=_soul_key(bot,"soul:reference:")
    click(_soul_key(bot,"soul:cancel:"))
    click(key)
    assert "устарела" in bot[-1][1]["text"]
    say("/soul")
    assert "Codex" in bot[-1][1]["text"]
    say(video={"file_id":"x","duration":61})
    assert "60 секунд" in bot[-1][1]["text"] and "7" not in tg.soul_video._pending


def test_soul_no_canned_response(bot,monkeypatch):
    s=tg.soul_video
    def login(*args):
        raise s.Problem("login")
    download=Mock()
    monkeypatch.setattr(s,"download",download)
    monkeypatch.setattr(s,"rpc",login)
    s.process("7","7","file","caption","photo")
    assert "вход" in bot[-1][1]["text"] and "<pre>" not in bot[-1][1]["text"]
    download.assert_not_called()


def test_soul_input_and_output(bot,monkeypatch):
    s=tg.soul_video
    jobs=[]
    def rpc(data,timeout):
        if data.get("status"):
            return {"ready":True}
        jobs.append(data)
        return {"prompt_en":"Use @Image1. Hold for <2s.", "observation_ru":"Поворот", "sources_ru":"Фон задан."}
    monkeypatch.setattr(s,"rpc",rpc)
    monkeypatch.setattr(s,"download",lambda key:b"clip")
    monkeypatch.setattr(s,"extract",lambda data:dict(sheets=["sheet"],speech="words",seconds=3))
    s.process("7","7","private_id","только промпт","photo")
    assert jobs==[dict(mode="photo",model="SOUL",caption="только промпт",sheets=["sheet"],speech="words",seconds=3)]
    assert bot[-1][1]["text"]=="<pre>Use @Image1. Hold for &lt;2s.</pre>"
    s.process("7","7","private_id","", "reference")
    assert "не вернул" in bot[-1][1]["text"]


def test_soul_reference_labels():
    s=tg.soul_video
    for model,image,video in (("Wan 3.0","Image 1","Video 1"),("SOUL","@Image1","@Video1"),
                              ("Seedance 2.5","@Image 1","@Video 1"),("HappyWan","@Image1","@Video1")):
        result=dict(prompt_en=f"Use {image} with {video}.",observation_ru="Поворот",sources_ru="Свет из ролика.")
        assert video in s.render(result,"reference",model,"")
        with pytest.raises(s.Problem):
            s.render(result,"photo",model,"")
    assert "Кого" in s.render({"question_ru":"Кого заменить?"},"photo","SOUL","")


@pytest.fixture
def uploads(bot,monkeypatch):
    monkeypatch.setattr(tg.video_upload,"_drafts",{})
    accounts=[{"id":"adelneuro","board":"a"},{"id":"alice_neuro","board":"b"}]
    monkeypatch.setattr(tg,"_accounts",lambda:accounts)
    monkeypatch.setattr(tg,"_publish_video",Mock())
    class Worker:
        def __init__(self,target,args,daemon):
            self.start=lambda:target(*args)
    monkeypatch.setattr(tg.threading,"Thread",Worker)
    say("/pinterest")
    click(_soul_key(bot,"ui:upload"))
    rows=bot[-1][1]["reply_markup"]["inline_keyboard"]
    click(next(b["callback_data"] for row in rows for b in row if b["text"]=="alice_neuro"))
    return bot


def test_single_account_album(uploads):
    for i in [1,2,2]:
        say(video={"file_id":str(i),"file_unique_id":str(i)},media_group_id="album",caption="override")
    assert len(tg.video_upload._drafts["7"].videos)==2
    review=next(b["callback_data"] for _,item in uploads if "reply_markup" in item
                for row in item["reply_markup"]["inline_keyboard"] for b in row
                if b["text"]=="Проверить список")
    click(review)
    assert "alice_neuro · 2" in uploads[-1][1]["text"]
    assert tg.video_upload.DESCRIPTION in uploads[-1][1]["text"]
    post=_soul_key(uploads,"upload:")
    click(post,who=9)
    tg._publish_video.assert_not_called()
    click(post)
    click(post)
    assert tg._publish_video.call_count==2
    assert [c.args[0] for c in tg._publish_video.call_args_list]==["1","2"]
    for c in tg._publish_video.call_args_list:
        assert c.args[2]==tg.video_upload.DESCRIPTION and c.kwargs["fixed"]
        assert [a["id"] for a in c.args[4]]==["alice_neuro"]


def test_stale_batch_is_not_published(uploads):
    say(document={"file_id":"f","mime_type":"video/mp4","file_name":"A & B.mp4"})
    click(_soul_key(uploads,"upload:"))
    first=_soul_key(uploads,"upload:")
    say(video={"file_id":"f2"})
    review=_soul_key(uploads,"upload:")
    click(first)
    click(review)
    assert "2 видео" in uploads[-1][1]["text"] and "A &amp; B" in uploads[-1][1]["text"]
    confirm=_soul_key(uploads,"upload:")
    tg._accounts()[1]["board"]="changed"
    click(confirm)
    tg._publish_video.assert_not_called()


def test_upload_size_and_cancel(uploads):
    say(video={"file_id":"big","file_size":21*1024*1024})
    assert not tg.video_upload._drafts["7"].videos
    say(video={"file_id":"ok"})
    click(_soul_key(uploads,"upload:"))
    post=_soul_key(uploads,"upload:")
    say("/cancel")
    click(post)
    tg._publish_video.assert_not_called()


def test_fixed_description_reaches_pinterest_unchanged(bot,tmp_path,monkeypatch):
    from pinbot import composio_publisher as cp, video_pins, texts
    monkeypatch.setattr(texts,"hook_text",lambda *_:pytest.fail("Unexpected AI copy"))
    monkeypatch.setattr(video_pins,"upload",lambda *_:"video")
    monkeypatch.setattr(cp,"board_id",lambda *_:"target")
    create=Mock(return_value={"id":"123"})
    monkeypatch.setattr(cp,"_run",create)
    video_pins.publish({"id":"alice_neuro","link":"https://example.org"},tmp_path/"v.mp4",
                       tg.video_upload.DESCRIPTION,fixed=True)
    args=create.call_args.args[2]
    assert args["description"]==tg.video_upload.DESCRIPTION
    assert args["title"]=="Как сделать? 👇🏽"
    assert args["link"]=="https://example.org" and args["board_id"]=="target"


@pytest.mark.parametrize("outcome",["ok","codex_timeout","codex_network","codex_limit","codex_access"])
def test_soul_progress_replaced_with_result(bot,monkeypatch,outcome):
    s=tg.soul_video
    monkeypatch.setattr(s,"_last_error","")
    monkeypatch.setattr(s,"download",lambda key:b"clip")
    monkeypatch.setattr(s,"extract",lambda data:dict(sheets=["sheet"],speech="",seconds=3))
    def rpc(data,timeout):
        if data.get("status"):
            return {"ready":True}
        if data.get("device"):
            return {"state":"ready"}
        assert s.diagnostics()["progress"]["stage"]=="codex"
        if outcome!="ok":
            raise s.Problem(outcome)
        return dict(prompt_en="Use @Image1.",observation_ru="Поворот",sources_ru="Фон")
    monkeypatch.setattr(s,"rpc",rpc)
    s.process("7","7","video","", "photo",mid=12)
    edits=[d for method,d in bot if method=="editMessageText"]
    assert len(edits)==4 and all(e["message_id"]==12 for e in edits)
    assert [e["text"][:7] for e in edits[:3]]==["1 из 3 ","2 из 3 ","3 из 3 "]
    assert ("<pre>" in edits[-1]["text"])==(outcome=="ok")
    assert s.diagnostics()["progress"] is None
    assert s._last_error==("" if outcome=="ok" else outcome)
    assert not any(m=="sendMessage" for m,_ in bot)

