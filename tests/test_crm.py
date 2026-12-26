import datetime as dt
import json
from unittest.mock import Mock

import pytest

from pinbot import crm, db, telegram_bot as tg


@pytest.fixture
def bot(tmp_path,monkeypatch):
    monkeypatch.setattr(db,"DATA",tmp_path)
    monkeypatch.setenv("TG_CLAIM_CODE","test")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN","offline")
    monkeypatch.setattr(tg,"_waiting",{})
    monkeypatch.setattr(tg,"_pending",{})
    monkeypatch.setattr(crm,"forms",{})
    monkeypatch.setattr(tg,"_accounts",lambda:[])
    monkeypatch.setattr(tg,"load_config",lambda:{"timezone":"Europe/Moscow"})
    monkeypatch.setattr(tg,"dry_run",lambda:True)
    db.set_state("tg_owner",json.dumps({"id":"42","code":"test"}))
    db.set_state("tg_me","AI_helppbot")
    calls = []
    def fake(method,**kw):
        if method=="answerCallbackQuery":
            return True
        assert method in ("sendMessage","editMessageText")
        assert str(kw["chat_id"])=="42" and len(kw["text"])<4096
        for row in kw["reply_markup"].get("inline_keyboard",[]):
            for b in row:
                assert "web_app" in b or len(b["callback_data"].encode())<=64
        calls.append(kw)
    monkeypatch.setattr(tg,"_call",fake)
    monkeypatch.setattr(crm.time,"sleep",lambda s:None)
    current=[dt.datetime(2026,12,30,15,12,tzinfo=crm.ZONE)]
    monkeypatch.setattr(crm,"now",lambda:current[0])
    return calls,current


def say(text,uid=42):
    tg.handle({"message":{"chat":{"type":"private","id":uid},"from":{"id":uid},"text":text}})


def btn(calls,name):
    return next(b["callback_data"] for row in calls[-1]["reply_markup"]["inline_keyboard"]
                for b in row if name in b["text"])


def click(data,uid=42,kind="private"):
    tg.handle({"callback_query":{"id":"a","from":{"id":uid},"data":data,
                                "message":{"chat":{"id":uid,"type":kind},"message_id":12}}})


def press(calls,*names):
    for name in names:
        click(btn(calls,name))


def create(bot,stage="Написал",name="anna_user"):
    say(f"@{name}\nhttps://www.instagram.com/{name}.ai/?igsh=abc")
    press(bot[0],stage)


def test_partners_menu_without_summary_button(bot):
    calls, _ = bot
    for filled in (False, True):
        if filled:
            create(bot)
        say("/partners")
        rows = calls[-1]["reply_markup"]["inline_keyboard"]
        assert all(b.get("callback_data") != "crm:summary" for row in rows for b in row)
        assert [b["text"] for b in rows[1]] == (["Все контакты", "Задачи"] if filled else ["Задачи"])
        press(calls, "Задачи")
        assert "Задачи" in calls[-1]["text"]
    say("/summary")
    assert "Сводка" in calls[-1]["text"]


def test_quick_and_daily(bot):
    calls,clock=bot
    create(bot)
    assert "31.12 в 10:00" in calls[-1]["text"]
    assert crm.select("42",1)["ig"]=="anna_user.ai"
    say("/summary")
    assert "<b>" in calls[-1]["text"] and "<i>" in calls[-1]["text"]
    assert calls[-1]["parse_mode"]=="HTML"
    calls.clear()
    clock[0]=clock[0].replace(day=31,hour=9,minute=59)
    crm.tick()
    assert not calls
    clock[0]+=dt.timedelta(minutes=1)
    db.set_state("paused","1")
    crm.tick()
    crm.tick()
    assert len(calls)==1 and "Написать ещё раз" in calls[0]["text"] and "anna_user" in calls[0]["text"]
    say("/start card_1")
    press(calls,"Изменить статус","Сотрудничество")
    assert "02.01 в 10:00" in calls[-1]["text"]
    clock[0]+=dt.timedelta(days=1)
    crm.tick()
    assert "Проконтролировать" not in calls[-1]["text"]
    clock[0]+=dt.timedelta(days=1)
    crm.tick()
    assert "проконтролировать" in calls[-1]["text"].lower()
    say("/start card_1")
    press(calls,"Готово")
    assert crm.select("42",1)["stage"]==2 and not crm.select("42",1)["due"]


def test_separate_fields_search_change_cancel(bot):
    calls,_=bot
    say("/crm")
    press(calls,"Новый")
    say("https://t.me/anya_22")
    say("https://instagram.com/reel/123/")
    assert not crm.select("42",1)
    say("instagram.com/Anna.news?igsh=xyz")
    press(calls,"Переговоры")
    assert not crm.select("42",1)["due"]
    say(crm.MENU)
    press(calls,"Найти")
    say("news")
    press(calls,"Исправить","Instagram")
    say("anna.new")
    assert crm.select("42",1)["ig"]=="anna.new"
    press(calls,"Напомнить","Проконсультировать","Своя дата")
    say("31.02 10:00")
    assert "будущую" in calls[-1]["text"]
    say("31.12 14:30")
    assert "Проконсультировать" in calls[-1]["text"]
    press(calls,"Изменить статус","Отказ")
    assert crm.select("42",1)["due"] is None
    press(calls,"Исправить","Удалить контакт","Да, удалить")
    assert not crm.select("42",1)
    say("/crm")
    press(calls,"Новый")
    say("/cancel")
    assert "42" not in crm.forms


def test_owner_only_no_lost_updates(bot):
    calls,_=bot
    say("/crm",9)
    click("crm:home",9)
    click("crm:home",42,"group")
    assert not calls
    say("@Alice_77 instagram.com/ALICE.ai")
    stale=btn(calls,"Отказ")
    press(calls,"Написал")
    click(stale)
    assert crm.select("42",1)["stage"]==0
    say("@alice_77 instagram.com/other")
    assert "уже есть" in calls[-1]["text"]
    say("@bob_999 instagram.com/alice.AI/")
    assert "уже есть" in calls[-1]["text"]
    assert not crm.select("42",2)
    assert not crm.select("77",1)
    click("crm:set:1:1:3",uid=77)
    assert crm.select("42",1)["stage"]==0
    click("crm:later:1:1")
    click("crm:set:1:1:3")
    assert crm.select("42",1)["stage"]==0
    assert "alice_77" not in str(tg.diagnostics()).lower()


def test_custom_delivery_retry_and_snooze(bot,monkeypatch):
    calls,clock=bot
    create(bot,"Переговоры")
    press(calls,"Напомнить","Проконсультировать","Через час")
    calls.clear()
    clock[0]+=dt.timedelta(hours=1)
    original=tg._call
    monkeypatch.setattr(tg,"_call",Mock(side_effect=RuntimeError("telegram offline")))
    with pytest.raises(RuntimeError):
        crm._deliver()
    monkeypatch.setattr(tg,"_call",original)
    crm.tick()
    assert not calls
    clock[0]+=dt.timedelta(minutes=6)
    crm.tick()
    crm.tick()
    assert len(calls)==1 and "Проконсультировать" in calls[0]["text"]
    press(calls,"На завтра")
    assert "31.12 в 10:00" in calls[-1]["text"]


def test_pages_and_report(bot):
    calls,clock=bot
    for i in range(13):
        create(bot,name=f"contact_{i}")
    say("/crm")
    assert "?start=list_0" in calls[-1]["text"]
    say("/start list_0")
    press(calls,"Далее")
    assert "Страница 2 из 3" in calls[-1]["text"]
    clock[0]+=dt.timedelta(days=2)
    say(crm.REPORT)
    assert "Просрочено · 13" in calls[-1]["text"]
    assert "Ещё 9" in calls[-1]["text"]
    press(calls,"Все задачи","Далее","Далее")
    assert "Страница 3 из 3" in calls[-1]["text"]
    say("/menu")
    assert tg.B_PARTNERS in [b["text"] for b in calls[-1]["reply_markup"]["inline_keyboard"][0]]


def test_invalid_profiles(bot):
    assert not crm.pair("@anna https://instagram.com/p/abc/")
    assert not crm.pair("@anna https://instagram.com.evil/test")
    assert not crm.pair("@anna instagram.com/abc<x>")
    assert crm.pair("instagram.com/abc t.me/anna")==("anna","abc")
    assert not crm.parse_handle("https://t.me/+abcdef","tg")
    assert crm.custom_time("01.01 10:30")==crm.stamp(dt.date(2027,1,1),10,30)


def test_scheduler(bot,monkeypatch):
    from pinbot import scheduler
    monkeypatch.setattr(scheduler,"load_config",lambda:{"timezone":"Europe/Moscow","accounts":[]})
    job=scheduler.build().get_job("crm_reminders")
    assert job.func is crm.tick
    assert job.trigger.interval.total_seconds()==60
    assert job.max_instances==1
    crm.tick()
    assert not bot[0]


def test_morning_retry_after_restart(bot,monkeypatch):
    calls,clock=bot
    create(bot)
    clock[0]+=dt.timedelta(days=1)
    original=tg._call
    monkeypatch.setattr(tg,"_call",Mock(side_effect=RuntimeError("telegram offline")))
    with pytest.raises(RuntimeError):
        crm._deliver()
    calls.clear()
    monkeypatch.setattr(tg,"_call",original)
    crm.forms.clear()
    crm.tick()
    assert not calls
    clock[0]+=dt.timedelta(minutes=6)
    crm.tick()
    crm.tick()
    assert len(calls)==1 and "Написать ещё раз" in calls[0]["text"]


def test_overdue_and_today_same_report(bot):
    calls,clock=bot
    create(bot,name="past_user")
    clock[0]+=dt.timedelta(days=1)
    create(bot,name="todays_user")
    clock[0]+=dt.timedelta(days=1)
    say("/summary")
    msg=calls[-1]["text"]
    assert msg.index("Просрочено")<msg.index("past_user")<msg.index("Сегодня")<msg.index("todays_user")
    assert msg.count("<b>")==msg.count("</b>")
    assert msg.count("<i>")==msg.count("</i>")
    assert "?start=card_2" in msg
    say("/start card_2")
    assert not calls[-1].get("message_id")


def test_quick_commands(bot):
    calls,clock=bot
    say("/new @anna_user https://www.instagram.com/anna.ai/?igsh=a")
    assert crm.select("42",1)["stage"]==0 and "31.12" in calls[-1]["text"]
    say("/new @ANNA_USER instagram.com/other")
    assert "уже есть" in calls[-1]["text"]
    say("/talk @anna_user")
    assert crm.select("42",1)["stage"]==1 and not crm.select("42",1)["due"]
    say("/remind @anna_user")
    press(calls,"Проконсультировать","Через час")
    assert "16:12" in calls[-1]["text"]
    say("/deal")
    say("anna_user")
    assert "01.01" in calls[-1]["text"]
    say("/tasks")
    assert "проконтролировать" in calls[-1]["text"].lower()
    say("/reject t.me/anna_user")
    assert not crm.select("42",1)["due"]
    say("/wrote @anna_user")
    assert "31.12" in calls[-1]["text"]
    say("/find anna.ai")
    assert "@anna_user" in calls[-1]["text"]
    say("/deal @unknown")
    assert "не найден" in calls[-1]["text"]
    assert crm.select("42",1)["stage"]==0
    say("/new")
    say("@user2")
    say("instagram.com/user2")
    press(calls,"Переговоры")
    assert crm.select("42",2)["stage"]==1


def test_registration(bot,monkeypatch):
    legacy={"command":"existing","description":"Другая команда"}
    calls=Mock(side_effect=[[legacy],True])
    monkeypatch.setattr(tg,"_call",calls)
    tg._register_commands()
    assert calls.call_args.args[0]=="setMyCommands"
    assert calls.call_args.kwargs["scope"]=={"type":"chat","chat_id":"42"}
    menu=calls.call_args.kwargs["commands"]
    assert legacy in menu
    assert set(crm.COMMANDS)<={i["command"] for i in menu}
    assert len(menu)==len({i["command"] for i in menu})
    assert db.get_state("tg_crm_commands")=="ready"
    db.set_state("tg_owner","")
    tg._register_commands()
    assert calls.call_count==2


def test_text_lists_and_safe_card_links(bot):
    calls,clock=bot
    for name in ("test_anna","test_ira"):
        create(bot,name=name)
    for cmd in ("/start list_0", "/find test_", "/tasks"):
        say(cmd)
        body=calls[-1]["text"]
        assert '<a href="https://t.me/test_anna">@test_anna</a> • <i>' in body
        assert 'https://t.me/AI_helppbot?start=card_1">написал</a></i>' in body
        assert "test_ira" in body
        assert "test_" not in str(calls[-1]["reply_markup"])
    say("/start card_1")
    assert "instagram.com/test_anna" in calls[-1]["text"]
    say("/start card_123456")
    assert "недоступна" in calls[-1]["text"]
    before=len(calls)
    say("/start card_1",uid=99)
    assert len(calls)==before
    say("/start delete_1")
    assert crm.select("42",1)["stage"]==0
    db.set_state("tg_me","")
    say("/list_0")
    assert "/card_1" in calls[-1]["text"]
    say("/card_1")
    assert "test_anna" in calls[-1]["text"]


def test_summary_many_long_handles(bot):
    calls,clock=bot
    for i in range(10):
        if i==5:
            clock[0]+=dt.timedelta(days=1)
        say("/new @"+"a"*31+str(i)+" instagram.com/example"+str(i))
    clock[0]+=dt.timedelta(days=1)
    say("/summary")
    assert "Просрочено · 5" in calls[-1]["text"]
    assert "Сегодня · 5" in calls[-1]["text"]
    assert calls[-1]["text"].count("start=card_")==8
    assert len(calls[-1]["reply_markup"]["inline_keyboard"])==1


def test_partner_row_uses_saved_instagram_profile(bot):
    calls, clock = bot
    say("@sample_one https://www.instagram.com/different.name/?igsh=discard")
    press(calls, "Переговоры")
    say("/start list_1")
    assert ('<a href="https://t.me/sample_one">@sample_one</a> • '
            '<i><a href="https://t.me/AI_helppbot?start=card_1">переговоры</a></i> • '
            '<a href="https://www.instagram.com/different.name/">Instagram</a>') in calls[-1]["text"]
    assert calls[-1]["disable_web_page_preview"]
    say("/start card_1")
    press(calls, "Исправить", "Instagram")
    say("changed.profile")
    say("/wrote @sample_one")
    say("/new @sample_two instagram.com/another.profile")
    clock[0] += dt.timedelta(days=1)
    for cmd in ("/start list_0", "/find sample_", "/tasks", "/summary"):
        say(cmd)
        body = calls[-1]["text"]
        for username, profile in (("sample_one","changed.profile"), ("sample_two","another.profile")):
            row = next(s for s in body.splitlines() if "@"+username in s)
            assert row.endswith(f' • <a href="https://www.instagram.com/{profile}/">Instagram</a>')
        assert "different.name" not in body



@pytest.mark.parametrize("waiting", ["limit", "videos", "add", "new", "ig", "confirm", "date",
                                     "search", "shortcut", "tg", "instagram", None])
def test_handle_interrupts_every_form(bot, waiting):
    calls, _ = bot
    create(bot, "Переговоры", "previous_partner")
    if waiting in ("limit","videos","add"):
        tg._waiting["42"] = waiting
    elif waiting:
        crm.wait("42", waiting, id=1, rev=1, name="previous_partner", cmd="reject", task=2)
    tg._pending["42"] = ("old-video",)
    say("@fresh_contact")
    assert crm.forms["42"]["mode"] == "ig"
    assert crm.forms["42"]["name"] == "fresh_contact"
    assert "42" not in tg._pending and tg._waiting == {"42":"crm"}
    assert "2 из 3" in calls[-1]["text"] and not crm.select("42",2)
    say("https://www.instagram.com/new.profile/?igsh=abc")
    assert "3 из 3" in calls[-1]["text"] and not crm.select("42",2)
    press(calls,"Написал")
    r = crm.select("42",2)
    assert r["tg"]=="fresh_contact" and r["ig"]=="new.profile" and r["task"]==0 and r["due"]
    assert crm.select("42",1)["rev"] == 1
    assert not db.get_state("video_channels") and not tg._waiting


def test_new_username_replaces_only_own_draft(bot):
    calls,_=bot
    crm.wait("other","ig",name="separate")
    say("@old_draft instagram.com/old.draft")
    stale=btn(calls,"Отказ")
    say("https://t.me/fresh_name")
    say("@last_name")
    click(stale)
    assert crm.forms["42"]["name"]=="last_name" and not crm.select("42",1)
    say("last.profile")
    press(calls,"Сотрудничество")
    assert crm.select("42",1)["tg"]=="last_name" and crm.select("42",1)["task"]==1
    assert crm.forms["other"]["name"]=="separate"
    say("/reject")
    say("@LAST_NAME")
    assert "Контакт уже есть" in calls[-1]["text"] and "last.profile" in calls[-1]["text"]
    assert crm.select("42",1)["stage"]==2 and not crm.select("42",2)
    say("/reject @last_name")
    assert crm.select("42",1)["stage"]==3


def test_quick_links_and_explicit_edits(bot):
    calls,_=bot
    say("/videos")
    say("https://telegram.me/first_user instagram.com/ig.demo")
    press(calls,"Переговоры")
    assert not db.get_state("video_channels")
    press(calls,"Исправить","Telegram")
    say("renamed_user")
    assert crm.select("42",1)["tg"]=="renamed_user"
    say("/videos")
    say("+demo_channel")
    assert json.loads(db.get_state("video_channels"))==["demo_channel"]
    say("/videos")
    say("t.me/other_user")
    assert crm.forms["42"]["name"]=="other_user"
    assert json.loads(db.get_state("video_channels"))==["demo_channel"]
    say("@untrusted_user",uid=99)
    assert "99" not in crm.forms and crm.forms["42"]["name"]=="other_user"

