"""Offline owner workflows. No customer data or network requests."""
import datetime as dt
import json
from unittest.mock import Mock
import pytest
from pinbot import telegram_bot as tg, db, crm, memory, radar, briefing, support, voice, video_stats, stats


@pytest.fixture
def bot(monkeypatch,tmp_path):
    monkeypatch.setattr(db,"DATA",tmp_path)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN","offline")
    monkeypatch.setenv("TG_CLAIM_CODE","test")
    monkeypatch.setattr(tg,"_waiting",{})
    monkeypatch.setattr(tg,"_pending",{})
    monkeypatch.setattr(tg,"dry_run",lambda:True)
    monkeypatch.setattr(tg.video_upload,"_drafts",{})
    monkeypatch.setattr(tg.soul_video,"_pending",{})
    monkeypatch.setattr(crm,"forms",{})
    monkeypatch.setattr(memory,"_queries",{})
    db.set_state("tg_owner",json.dumps({"id":"42","code":"test"}))
    db.set_state("tg_me","AI_helppbot")
    db.set_state("tg_shared_workspace","42")
    db.set_state("tg_secondary_menu","ready")
    out=[]
    def api(method,**kw):
        if method=="answerCallbackQuery":return True
        assert method in ("sendMessage","editMessageText","sendPhoto","sendVideo","sendVoice")
        assert len(kw.get("text",""))<=4096
        for row in kw.get("reply_markup",{}).get("inline_keyboard",[]):
            for b in row:assert len(b.get("callback_data","").encode())<=64
        out.append(kw)
    monkeypatch.setattr(tg,"_call",api)
    day=[dt.datetime(2027,1,1,9,59,tzinfo=crm.ZONE)]
    monkeypatch.setattr(crm,"now",lambda:day[0])
    monkeypatch.setattr(radar,"fetch",Mock(side_effect=RuntimeError("no network")))
    return out,day


def say(text="",uid=42,**kw):
    tg.handle({"message":{"chat":{"type":"private","id":uid},"from":{"id":uid},"text":text,**kw}})


def press(value,uid=42):
    tg.handle({"callback_query":{"id":"a","from":{"id":uid},"message":{"chat":{"type":"private","id":uid},
              "message_id":12},"data":value}})


def test_save_search_scope_and_delete(bot):
    calls,_=bot
    say("/save <Зелёный> экран для Даши")
    assert "&lt;Зелёный&gt;" in calls[-1]["text"]
    say("/save <Зелёный> экран для Даши")
    assert "дубль" in calls[-1]["text"]
    say("/recall зелен экран")
    assert "Даши" in calls[-1]["text"]
    press("mem:open:1",tg.SECONDARY_ID)
    assert "Даши" not in calls[-1]["text"]
    press("mem:delete:1",tg.SECONDARY_ID)
    press("mem:open:1")
    assert "Даши" in calls[-1]["text"]
    press("mem:confirm:1")
    assert "Удалить" in calls[-1]["text"]
    press("mem:delete:1")
    say("/brain")
    assert "мозг · 0" in calls[-1]["text"]
    say("/save api_key=test-secret")
    assert "test-secret" not in calls[-1]["text"]


def test_forward_is_not_a_command_and_memory_does_not_replace_upload(bot,monkeypatch):
    calls,_=bot
    say("/pause",forward_origin={"type":"user"})
    assert not db.get_state("paused") and "/pause" in calls[-1]["text"]
    say("@partner",forward_origin={"type":"user"})
    assert "Сохранено" in calls[-1]["text"]
    say("Идея: закат над городом")
    assert "Идеи" in calls[-1]["text"]
    say("https://example.org/ref")
    assert "Ссылки" in calls[-1]["text"]
    say("/save",reply_to_message={"text":"промпт для ролика"})
    assert "Промпты" in calls[-1]["text"]
    say(voice={"file_id":"m","duration":12},forward_origin={"type":"user"})
    assert "Аудио" in calls[-1]["text"]
    say(video={"file_id":"v","duration":7},forward_origin={"type":"user"})
    assert "Сохранено" in calls[-1]["text"] and "Промпт SOUL" in str(calls[-1])
    press("mem:send:7")
    assert calls[-1]["video"]=="v"
    monkeypatch.setattr(tg.video_upload,"receive",lambda *a:True)
    say(video={"file_id":"upload"},forward_origin={"type":"channel"})
    say("wrong owner",uid=100,forward_origin={"type":"user"})
    monkeypatch.setattr(tg.support,"handle",Mock())
    tg.handle({"business_message":{"text":"client","forward_origin":{"type":"channel"}}})
    with memory.database() as c:
        assert c.execute("SELECT COUNT(*) FROM notebook").fetchone()[0]==7


def test_forms_and_pagination(bot):
    calls,_=bot
    press("mem:save")
    say(photo=[{"file_id":"image","file_unique_id":"one"}],caption="Референс")
    assert "Изображения" in calls[-1]["text"]
    for i in range(7):say(f"Запомни мысль {i}")
    press("mem:search")
    say("мысль")
    action=next(b["callback_data"] for row in calls[-1]["reply_markup"]["inline_keyboard"] for b in row if "Дальше" in b["text"])
    assert "мысль" not in action
    press(action)
    assert "мысль 0" in calls[-1]["text"]
    press("mem:search")
    say("@direct_user")
    assert "Instagram" in calls[-1]["text"]
    say("/cancel")
    say("/brain")
    assert "мозг · 8" in calls[-1]["text"]


def test_one_morning_brief_even_without_contacts(bot):
    calls,clock=bot
    start=crm.stamp(clock[0].date(),0)
    with voice.database() as c:
        c.executemany("INSERT INTO voice_reminders VALUES(?,?,?,?,?,0)",[
            ("one","42","42",start+40000,"Встреча <план>"),
            ("two","42",tg.SECONDARY_ID,start+40000,"Другой аккаунт")])
    with db.conn() as c:
        stats._tables(c)
        video_stats.setup(c)
        c.execute("INSERT INTO posts(status,pin_id,created_at) VALUES('posted','1',?)",(start-15,))
        c.execute("INSERT INTO metrics(pin_id,impressions) VALUES('1',0)")
        c.execute("INSERT INTO video_pins(account_id,pin_id,created_at) VALUES('ac','2',?)",(start-40,))
        c.execute("INSERT INTO video_measurements(account_id,pin_id,sample,views) VALUES('ac','2','latest',304)")
    crm.tick()
    assert not calls
    clock[0]+=dt.timedelta(minutes=1)
    crm.tick()
    crm.tick()
    assert len(calls)==1
    msg=calls[-1]["text"]
    assert "показы —" in msg and "Просмотры видео · 304" in msg and "Сводка" in msg
    assert "Встреча &lt;план&gt;" in msg and "Другой аккаунт" not in msg
    assert "Конкуренты" in msg and "Второй мозг" in msg and "временно нет данных" not in msg
    say("/morning",uid=tg.SECONDARY_ID)
    assert "Встреча" not in calls[-1]["text"] and "Другой аккаунт" in calls[-1]["text"]
    assert not radar.fetch.called


def test_sections_degrade_independently(bot,monkeypatch):
    calls,_=bot
    monkeypatch.setattr(briefing,"pinterest",Mock(side_effect=ValueError("private")))
    press("day:show")
    text=calls[-1]["text"]
    assert "private" not in text and "временно нет данных" in text and "Партнёры" in text


def test_snapshots_baseline_comparison_and_failure(bot,monkeypatch):
    calls,clock=bot
    now=[int(clock[0].timestamp())]
    monkeypatch.setattr(radar.time,"time",lambda:now[0])
    radar.fetch.side_effect=None
    radar.fetch.return_value={"price":["$2","$5"],"promo":[]}
    radar.scan("syntx")
    assert not radar.report("42")[1]
    now[0]+=21600
    radar.fetch.side_effect=ValueError("secret")
    radar.scan("syntx")
    assert radar.status("42")["failed"]==["syntx"]
    now[0]+=3600
    radar.fetch.side_effect=None
    radar.fetch.return_value={"price":["$3","$5"],"promo":["Save 10%"]}
    radar.scan("syntx")
    say("/watch")
    text=calls[-1]["text"]
    assert "SYNTX" in text and "$2" in text and "$3" in text and "Save 10%" in text
    now[0]+=21600
    radar.scan("syntx")
    assert len(radar.report("42")[1])==2
    press("radar:toggle:1",tg.SECONDARY_ID)
    assert radar.status("42")["sources"]==len(radar.SITES)
    press("radar:toggle:1")
    assert radar.status("42")["sources"]==len(radar.SITES)-1


def test_radar_public_only_and_old_posts_do_not_reappear(bot):
    calls,_=bot
    say("/watch https://example.net/private")
    assert not radar.fetch.called
    with pytest.raises(ValueError):radar.source("@evil/../../admin")
    html='<div class="tgme_widget_message" data-post="NewsChannel/14"><p class="tgme_widget_message_text">&lt;launch&gt;</p></div>'
    new=radar.parse("@newschannel",html)
    delta=list(radar.diff("@newschannel",{"post":{"12":"old"}},new))
    assert delta==[("post","<launch>","https://t.me/newschannel/14")]
    assert not list(radar.diff("@newschannel",{"post":{"17":"later"}},new))
    with pytest.raises(ValueError):radar.parse("pika","<h1>Loading</h1>")
    assert radar.parse("krea","<b>$10</b><div>$9</div><div>Save 20%</div>")["promo"]==["Save 20%"]
    assert radar.parse("rnews","<p>Dec 1, 2026</p><p>Pro</p><p>Feature 1</p><p>Dec 2, 2026</p><p>Pro</p><p>Feature 2</p>")["news"]==["Feature 1","Feature 2"]



def test_today_page_and_new_plan_label(bot,monkeypatch):
    calls,_=bot
    snap=radar.parse("krea","<h3>Basic</h3><span>$8</span><h3>Max</h3><span>$20</span><p>$12</p>")
    assert snap["price"]==["Basic $8","Max $20","Max $12"]
    radar.fetch.side_effect=None
    radar.fetch.return_value=snap
    radar.scan("krea")
    press("radar:today")
    assert "Basic  ·  $8" in calls[-1]["text"] and "Max  ·  $20 / $12" in calls[-1]["text"]
    assert not radar.report("42")[1]


def test_daily_retry_and_html_escaping(bot,monkeypatch):
    calls,clock=bot
    crm.tick()
    clock[0]+=dt.timedelta(minutes=1)
    original=tg._call
    monkeypatch.setattr(tg,"_call",Mock(side_effect=RuntimeError("test")))
    crm.tick()
    monkeypatch.setattr(tg,"_call",original)
    crm.tick()
    assert not calls
    clock[0]+=dt.timedelta(minutes=6)
    crm.tick()
    crm.tick()
    assert len(calls)==1 and not db.get_state("crm_error")
    press("mem:save")
    say("A & B <item>")
    assert "A &amp; B &lt;item&gt;" in calls[-1]["text"]


def test_reply_files_and_search_privacy(bot):
    calls,_=bot
    say("/save",reply_to_message={"document":{"file_name":"Летний план.pdf","file_unique_id":"one","file_id":"fake"}})
    say("/recall летний")
    assert "Летний план" in calls[-1]["text"]
    say("/recall летний",uid=tg.SECONDARY_ID)
    assert "Летний план" not in calls[-1]["text"]
    assert "Летний план" not in str(tg.diagnostics())

