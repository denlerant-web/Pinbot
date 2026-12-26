"""Business Bot API fixtures. No live Telegram account or customer data."""
import json
import time

import pytest

from pinbot import db, support as desk, telegram_bot as bot


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setenv("TG_CLAIM_CODE", "private-test")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-bot")
    db.set_state("tg_owner", json.dumps({"id": "42", "code": "private-test"}))
    db.set_state("tg_me", "AI_helppbot")
    bot._bind_workspace({"username": "AI_helppbot"})
    monkeypatch.setattr(desk, "_prompts", {})
    monkeypatch.setattr(desk, "_invite", None)
    calls = []

    def fake(method, **params):
        calls.append((method, params))
        if method == "getBusinessConnection":
            return connection()
        if method == "getMe":
            return dict(can_connect_to_business=True)
        if method == "getMyCommands":
            return []
        return {"message_id": len(calls)}
    monkeypatch.setattr(bot, "_call", fake)
    return calls


def connection(uid=42, conn="c1", enabled=True, reply=True):
    return {"id": conn, "user": {"id": uid}, "user_chat_id": uid, "date": int(time.time()),
            "rights": {"can_reply": reply}, "is_enabled": enabled}


def connect(*args, **kw):
    bot.handle({"business_connection": connection(*args, **kw)})


def incoming(mid=1, who=91, text="Не работает", conn="c1", edited=False, **kwargs):
    data = {"message_id": mid, "date": int(time.time()), "business_connection_id": conn,
            "chat": {"id": who, "type": "private"}, "from": {"id": who, "first_name":"<name>"},
            "text": text, **kwargs}
    bot.handle({"edited_business_message" if edited else "business_message": data})


def say(text, uid=42, **kw):
    bot.handle({"message": {"chat":{"id":uid, "type":"private"}, "from":{"id":uid}, "text":text, **kw}})


def click(action, uid=42, kind="private"):
    bot.handle({"callback_query": {"from":{"id":uid}, "id":"a", "data":action,
                "message":{"message_id":44, "chat":{"type":kind,"id":uid}}}})


def button(api, label):
    return next(b["callback_data"] for r in api[-1][1]["reply_markup"]["inline_keyboard"]
                for b in r if b["text"] == label)


def business(api):
    return [p for method,p in api if method=="sendMessage" and p.get("business_connection_id")]


def enable_auto(api):
    say("/support")
    click(button(api,"Настроить автоответ"))
    click(button(api,"Включить"))


def test_setup(api):
    me = dict(username="AI_helppbot",id=4)
    desk.configure(me)
    assert ("setMySettings", {"can_connect_to_business":True}) in api
    assert desk.diagnostics()["ready"]
    desk.configure(me)
    assert len([c for c in api if c[0]=="setMySettings"]) == 1
    bot._register_commands()
    assert "support" in {i["command"] for i in api[-1][1]["commands"]}
    say("/support")
    assert "@AI_helppbot" in api[-1][1]["text"]


def test_owner_reply_and_dedup(api):
    connect()
    incoming(text="/pause <b>тест</b>")
    assert not db.get_state("paused")
    assert not business(api)
    assert "&lt;b&gt;" in api[-1][1]["text"]
    send = button(api, "Отправить")
    incoming(text="/pause")
    click(send, 99)
    click(send, int(bot.SECONDARY_ID))
    click(send, kind="group")
    assert not business(api)
    click(send)
    click(send)
    result, = business(api)
    assert result["chat_id"] == 91 and result["business_connection_id"] == "c1"
    assert result["reply_parameters"]["message_id"] == 1
    assert "reply_markup" not in result
    assert not db.get_state("paused")
    assert "name" not in json.dumps(desk.diagnostics())


def test_business_updates_never_enter_commands(api):
    connect(99)
    assert api == []
    connect()
    api.clear()
    incoming(**{"from":{"id":33}})
    incoming(**{"from":{"id":91,"is_bot":True}})
    incoming(sender_business_bot={"id":123})
    incoming(chat={"id":91,"type":"group"})
    incoming(date=int(time.time())-86401)
    assert not api
    incoming(text="@someone", video={"file_id":"x"})
    assert not bot._pending.get("91")
    assert not business(api)
    assert api[-1][1]["chat_id"] == "42"


def test_revised_deleted_and_expired(api):
    connect()
    incoming()
    old = button(api,"Отправить")
    incoming(edited=True, text="Уточнение")
    updated = button(api,"Отправить")
    click(old)
    bot.handle({"deleted_business_messages":{"business_connection_id":"c1",
               "chat":{"id":91},"message_ids":[1]}})
    click(updated)
    incoming(2)
    latest = button(api,"Отправить")
    with desk.database() as c:
        c.execute("UPDATE support_chats SET stamp=0")
    click(latest)
    desk.purge()
    with desk.database() as c:
        assert not c.execute("SELECT * FROM support_chats").fetchall()
    assert not business(api)


def test_edit_flow(api):
    connect()
    incoming()
    old = button(api, "Отправить")
    click(button(api,"Изменить"))
    prompt = {"message_id":len(api),"text":api[-1][1]["text"]}
    say("@service <hello>", reply_to_message=prompt)
    new = button(api,"Отправить")
    click(old)
    assert not business(api)
    click(new)
    assert business(api)[0]["text"] == "@service <hello>"


def test_auto_opt_in_and_takeover(api):
    connect()
    enable_auto(api)
    incoming()
    incoming()
    incoming(2)
    incoming(3, **{"from":{"id":42}})
    incoming(4)
    assert len(business(api)) == 1 and business(api)[0]["text"] == desk.ACK
    incoming(5, who=93, date=int(time.time())-500)
    assert len(business(api)) == 1
    incoming(6, who=94)
    assert len(business(api)) == 2
    say("/support")
    click(button(api,"Пауза"))
    incoming(7, who=98)
    assert len(business(api)) == 2


def test_rights_and_disconnect(api):
    connect()
    incoming()
    send = button(api, "Отправить")
    connect(reply=False)
    click(send)
    connect(enabled=False)
    incoming(2)
    click(send)
    assert not business(api)
    assert not desk.diagnostics()["connected"]
    connect(conn="reconnected")
    incoming(3,conn="reconnected")
    click(send)
    assert not business(api)


def test_failed_delivery_never_resends_on_repeat(api,monkeypatch):
    incoming()
    send = button(api,"Отправить")
    real = bot._call
    def fail(method,**kw):
        result = real(method,**kw)
        if method=="sendMessage" and kw.get("business_connection_id"):
            raise TimeoutError
        return result
    monkeypatch.setattr(bot,"_call",fail)
    click(send)
    click(send)
    assert len(business(api)) == 1
    assert "support_error" not in str(api)


def test_separate_support_no_workspace_access(api):
    say("/support")
    click(button(api, "Подключить другой аккаунт"))
    invite = "/start support_"+desk._invite[2]
    say(invite, 77)
    say(invite, 78)
    assert desk.scope("77") == "42" and not bot.workspace("77") and not desk.scope("78")
    say("/pause",77)
    assert not db.get_state("paused")
    connect(77, "dedicated")
    incoming(conn="dedicated")
    assert api[-1][1]["chat_id"]=="77"
    action = button(api, "Отправить")
    click(action,42)
    assert not business(api)
    click(action,77)
    assert business(api)[0]["business_connection_id"]=="dedicated"
    say("/support")
    click(button(api,"Отключить отдельный аккаунт"))
    click(button(api,"Отключить"))
    assert not desk.scope("77")



def test_exact_rules(api):
    connect()
    click(button(api, "База ответов"))
    click(button(api, "＋ Новый шаблон"))
    prompt = {"message_id":len(api),"text":api[-1][1]["text"]}
    say("Где помощь?\nУточните вопрос в этом чате.", reply_to_message=prompt)
    enable = button(api, "Включить ответы по базе")
    incoming(1, text="Где помощь?")
    assert not business(api)
    click(enable)
    incoming(2, text="Где помощь? Дополнительный вопрос")
    incoming(3, text="Где помощь?", photo=[{}])
    incoming(4, text="Где помощь?", forward_origin={"type":"user"})
    assert not business(api)
    incoming(5, text="ГДЕ  помощь?!")
    incoming(6, text="где помощь")
    assert len(business(api)) == 1
    assert business(api)[0]["text"] == "Уточните вопрос в этом чате."
    incoming(7, who=111, text="Где помощь?")
    assert len(business(api)) == 2
    say("/support")
    click(button(api, "База ответов"))
    click(button(api, "где помощь"))
    click(button(api, "Удалить"))
    assert desk._link("42")["mode"] == "draft"


def test_second_owner_inbox(api):
    connect(int(bot.SECONDARY_ID),"second")
    incoming(conn="second")
    assert api[-1][1]["chat_id"] == bot.SECONDARY_ID
    action = button(api,"Отправить")
    click(action)
    assert not business(api)
    click(action,int(bot.SECONDARY_ID))
    assert len(business(api)) == 1

