"""Voice command integration using a private SQLite file and a mock Telegram transport."""
import datetime as dt
import json
from types import SimpleNamespace
import pytest
from pinbot import db, telegram_bot as tg, voice, speech, crm


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(db,"DATA",tmp_path)
    monkeypatch.setenv("TG_CLAIM_CODE","test")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN","offline")
    db.set_state("tg_owner",json.dumps({"id":"42","code":"test"}))
    db.set_state("tg_me","AI_helppbot")
    tg._bind_workspace({"username":"AI_helppbot"})
    calls=[]
    def call(method, **params):
        calls.append((method,params))
        if method=="getMyCommands":
            return []
        return {"message_id":88}
    monkeypatch.setattr(tg,"_call",call)
    monkeypatch.setattr(tg,"_waiting",{})
    monkeypatch.setattr(tg,"_pending",{})
    monkeypatch.setattr(crm,"forms",{})
    monkeypatch.setattr(voice,"_confirm",{})
    monkeypatch.setattr(voice,"_busy",set())
    monkeypatch.setattr(voice,"_executor", SimpleNamespace(submit=lambda f,*args:f(*args)))
    monkeypatch.setattr(voice,"_ready",False)
    monkeypatch.setattr(voice,"_error",None)
    monkeypatch.setattr(speech,"download",lambda key: key)
    monkeypatch.setattr(speech,"transcribe",lambda audio:audio)
    return calls


def note(text, uid=42, **kw):
    tg.handle(dict(message={"chat":{"type":"private","id":uid},"from":{"id":uid},
                            "voice":{"duration":3,"file_id":text},**kw}))


def click(value,uid=42):
    tg.handle({"callback_query":{"from":{"id":uid},"data":value,"id":"query",
               "message":{"message_id":88,"chat":{"type":"private","id":uid}}}})


def action(api):
    return api[-1][1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]


@pytest.mark.parametrize("text,cmd",[
    ("Джарвис, покажи статистику Пинтерест за неделю.","stats"),
    ("Джарвис, покажи статистику по интерес за неделю.","stats"),
    ("Покажи задачи.","tasks"),("Открой тринды!","trends"),("Покажи сводку по партнёрам.","summary"),
    ("Напиши промпт для видео, девушка выходит из красного автомобиля.","prompt"),
    ("Статистика...","stats"),("Покажи последние пины...","posts"),("Поддержка.","support"),
    ("Возобнови автопостинг.","resume"),("Покажи расписание.","schedule"),
    ("Открой партнёров.","partners"),("Кому сегодня нужно написать?","summary"),
    ("Никогда не запускай автопостинг",""),("Поставь на паузу публикации и удали всё",""),
    ("/pause",""),("Выполни команду на сервере",""),("Опубликуй ролик",""),
    ("Не надо, напомни через 5 минут",""),("Покажи статистику за год",""),
])
def test_intent(text,cmd):
    assert voice.intent(text)[0]==cmd


def test_access_and_source(api,monkeypatch):
    calls=[]
    monkeypatch.setattr(speech,"download",lambda f:calls.append(f) or f)
    note("Задачи",uid=34)
    note("Задачи",chat={"type":"group","id":42})
    note("Задачи",**{"from":{"id":99}})
    note("Задачи",forward_origin={"type":"user"})
    note("Задачи",via_bot={})
    note("Задачи",voice={"file_id":"large","duration":91})
    monkeypatch.setattr(tg.support,"handle",lambda u:None)
    tg.handle({"business_message":{"voice":{"file_id":"client"}}})
    assert calls==[]
    note("Голосовые команды",int(tg.SECONDARY_ID))
    assert calls==["Голосовые команды"] and api[-1][1]["chat_id"]==tg.SECONDARY_ID
    assert "90 секунд" in api[-1][1]["text"]


def test_command_keeps_form(api,monkeypatch):
    crm.wait("42","new")
    tg._pending["42"]=("a",)
    monkeypatch.setattr(tg,"stats_text",lambda:"Weekly stats")
    note("Статистика")
    assert api[-1][1]["text"]=="Weekly stats"
    assert crm.forms["42"]["mode"]=="new" and tg._waiting["42"]=="crm"
    assert "42" in tg._pending


def test_changes_require_fresh_private_confirmation(api, monkeypatch):
    monkeypatch.setattr(tg,"_mode",lambda:"Пауза")
    note("Поставь на паузу публикации")
    yes=action(api)
    assert yes.startswith("voice:yes:") and not db.get_state("paused")
    click(yes,int(tg.SECONDARY_ID))
    assert not db.get_state("paused")
    click(yes)
    assert db.get_state("paused")=="1"
    note("Возобнови автопостинг")
    resume=action(api)
    click(resume.replace(":yes:",":no:"))
    click(resume)
    assert db.get_state("paused")=="1"
    note("Возобнови автопостинг")
    resume=action(api)
    monkeypatch.setattr(voice.time,"monotonic",lambda:10**12)
    click(resume)
    assert db.get_state("paused")=="1"


def test_private_reminder(api,monkeypatch):
    now=crm.now()
    monkeypatch.setattr(crm,"now",lambda:now)
    uid=int(tg.SECONDARY_ID)
    note("Джарвис, напомни, через 15 минут позвонить блогеру.",uid)
    yes=action(api)
    with voice.database() as c:
        assert not c.execute("SELECT * FROM voice_reminders").fetchone()
    click(yes,uid)
    click(yes,uid)
    with voice.database() as c:
        row, = c.execute("SELECT * FROM voice_reminders").fetchall()
    assert row["due"]==int(now.timestamp())+900 and row["body"]=="позвонить блогеру"
    api.clear()
    voice.tick()
    assert not api
    monkeypatch.setattr(voice.time,"time",lambda:row["due"])
    voice.tick()
    voice.tick()
    assert len(api)==1 and api[0][1]["chat_id"]==str(uid)
    assert "позвонить блогеру" in api[0][1]["text"]


def test_remove_reminder(api):
    note("Напомни завтра в 12 написать Даше.")
    click(action(api))
    click("voice:list")
    remove=action(api)
    assert "написать Даше" in api[-1][1]["text"] and "12:00" in api[-1][1]["text"]
    click(remove, int(tg.SECONDARY_ID))
    click("voice:list")
    assert "написать Даше" in api[-1][1]["text"]
    click(remove)
    assert "Список пуст" in api[-1][1]["text"]


def test_reminder_parsing():
    now=dt.datetime(2026,1,1,15,tzinfo=crm.ZONE)
    assert voice.reminder("завтра в двенадцать написать Даше",now)==(now+dt.timedelta(hours=21),"написать Даше")
    assert voice.reminder("сегодня в 18:20 позвонить",now)[0].minute==20
    assert voice.reminder("завтра в 5 вечера позвонить",now)[0].hour==17
    assert voice.reminder("через час проверить видео",now)[0].hour==16
    for s in ("сегодня в 12 написать","завтра в 60:33 напомнить","через два дня","завтра написать","через сто лет","в пятницу", "завтра в 22 15 проверить"):
        assert not voice.reminder(s,now)


def test_failed_download_no_credentials(api,monkeypatch):
    def fail(_):
        raise RuntimeError("fake-private-url")
    monkeypatch.setattr(speech,"download",fail)
    note("fake-voice-id")
    assert "fake" not in str(voice.diagnostics())+str(api)
    assert not voice._busy


def test_invalid_audio():
    for data in (b"",b"mp3",b"OggS"+"x".encode()*100,b"OggSOpusHead"+bytes(speech.LIMIT)):
        with pytest.raises(ValueError):
            speech.transcribe(data)


def test_no_arbitrary_command_or_html(api):
    note("Удали все пины <b>текст</b>")
    assert "&lt;b&gt;" in api[-1][1]["text"]
    note("Напиши промпт для видео девушка бежит под дождём")
    assert "девушка бежит" in api[-1][1]["text"] and "<pre>" in api[-1][1]["text"]
    assert not voice._confirm


def test_slash(api):
    tg._register_commands()
    assert {"voice","reminders"}.issubset({c["command"] for c in api[-1][1]["commands"]})
    tg.handle({"message":{"chat":{"type":"private","id":42},"from":{"id":42},"text":"/voice"}})
    assert "Голосовое управление" in api[-1][1]["text"]
