"""Business Bot API fixtures. No live Telegram account or customer data."""
import json
import time

import pytest

from pinbot import db, renewal, support as desk, telegram_bot as bot


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setenv("TG_CLAIM_CODE", "private-test")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-bot")
    db.set_state("tg_owner", json.dumps({"id": "42", "code": "private-test"}))
    db.set_state("tg_me", "AI_helppbot")
    bot._bind_workspace({"username": "AI_helppbot"})
    db.set_state(desk._photo_key("42", "42"), "approved-photo")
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
    return [p for method,p in api if method in ("sendMessage","sendPhoto") and p.get("business_connection_id")]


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


@pytest.fixture
def clock(api, monkeypatch):
    now = [int(time.time())]
    monkeypatch.setattr(time, "time", lambda: now[0])

    def advance(seconds):
        now[0] += seconds
        for _ in range(10):
            if desk.poll_timeout() != 0:
                break
            desk.dispatch_due()
    return advance


def test_auto_opt_in_and_takeover(api, clock):
    connect()
    enable_auto(api)
    incoming(text="Как отписаться?")
    incoming(text="Как отписаться?")
    incoming(2, text="Пожалуйста")
    incoming(3, **{"from":{"id":42}})
    incoming(4, text="Как отписаться?")
    incoming(5, who=93, text="Как отписаться?", date=int(time.time())-500)
    clock(300)
    assert not business(api)
    incoming(6, who=94, text="Как отписаться?")
    clock(300)
    assert len(business(api)) == 1
    incoming(7, who=98, text="Как отписаться?")
    say("/support")
    click(button(api,"Пауза"))
    clock(300)
    assert len(business(api)) == 1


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



def test_exact_rules(api, clock):
    connect()
    click(button(api, "База ответов"))
    click(button(api, "＋ Новый шаблон"))
    prompt = {"message_id":len(api),"text":api[-1][1]["text"]}
    say("Где помощь?\nУточните вопрос в этом чате.", reply_to_message=prompt)
    enable = "helpdesk:faq:" + desk._link("42")["revision"]
    incoming(1, text="Где помощь?")
    assert not business(api)
    click(enable)
    assert desk._link("42")["mode"] == "draft"
    enable_auto(api)
    incoming(2, text="Где помощь? Дополнительный вопрос")
    incoming(3, text="Где помощь?", photo=[{}])
    incoming(4, text="Где помощь?", forward_origin={"type":"user"})
    assert not business(api)
    incoming(5, text="ГДЕ  помощь?!")
    incoming(6, text="где помощь")
    assert "Уточните вопрос в этом чате." in api[-1][1]["text"]
    incoming(7, who=111, text="Где помощь?")
    clock(300)
    assert not business(api)
    assert "Уточните вопрос в этом чате." in api[-1][1]["text"]
    say("/support")
    click(button(api, "База ответов"))
    click(button(api, "где помощь"))
    click(button(api, "Удалить"))
    assert desk._link("42")["mode"] == "renewal"
    with desk.database() as c:
        assert not c.execute("SELECT * FROM support_rules").fetchall()


def test_second_owner_inbox(api):
    connect(int(bot.SECONDARY_ID),"second")
    incoming(conn="second")
    assert api[-1][1]["chat_id"] == bot.SECONDARY_ID
    action = button(api,"Отправить")
    click(action)
    assert not business(api)
    click(action,int(bot.SECONDARY_ID))
    assert len(business(api)) == 1



ME = dict(username="AI_helppbot", id=4, can_connect_to_business=True)


def test_rollout_once_existing_only(api, clock):
    connect()
    incoming(text="Отмените подписку")
    desk.configure(ME)
    assert desk.diagnostics()["renewal_enabled"] == 1
    assert desk.diagnostics()["delay_seconds"] == 300
    clock(300)
    assert not business(api)
    incoming(who=94, text="Отмените подписку")
    clock(180)
    desk.configure(ME)
    clock(119)
    assert desk.poll_timeout() == 1 and not business(api)
    clock(1)
    assert len(business(api)) == 1
    say("/support")
    click(button(api,"Только черновики"))
    desk.configure(ME)
    assert desk.diagnostics()["renewal_enabled"] == 0


@pytest.mark.parametrize("reason", ["new", "paused", "two", "readonly", "other"])
def test_no_implicit_consent(api, reason):
    if reason != "new":
        connect(reply=reason != "readonly")
    if reason == "paused":
        click(button(api,"Пауза"))
    if reason == "two":
        connect(int(bot.SECONDARY_ID),"second")
    desk.configure(ME if reason != "other" else dict(ME,username="anotherbot"))
    if reason == "new":
        connect()
        desk.configure(ME)
    assert desk.diagnostics()["renewal_enabled"] == 0


@pytest.mark.parametrize("text", [
    "Добрый день! Подскажите, как отключить автопродление?", "отмените подписку",
    "Как отписаться?", "Как отменить подписку в боте?", "Не хочу больше платить.",
    "как откючить подпсику?", "Не хочу продлевать подписку", "Отменить ежемесячные списания",
    "отказаться от подписки", "хочу отключить обновление пакета", "Уберите автоплатёж",
    "хочу отписатся", "отключите подписку и автопродление отключите", "отмена подписки",
])
def test_simple_requests(text):
    assert renewal.match(text) == renewal.STANDARD


@pytest.mark.parametrize("text", [
    "Почему списали деньги?", "За что списались деньги?", "За что списали 399 рублей?",
    "Почему у меня сняли деньги с карты?", "Что за списание?", "За что списали 999₽?",
    "Здравствуйте! Почему списали деньги? Как отключить подписку?",
    "Как отключить автопродление и зачем сняли деньги?",
])
def test_payment_questions(text):
    assert renewal.match(text) == renewal.BILLING


@pytest.mark.parametrize("text", [
    "Привет!", "Как включить автопродление?", "Не отменяйте подписку!", "Не хочу отменять подписку",
    "Отмените подписку и верните деньги", "Отключить подписку. Я не покупала ничего",
    "Хочу возврат", "Как отключить автопродление? Не работает кнопка", "Я не оформлял подписку",
    "Списали дважды", "Уже отменила, опять списали", "Что за списание? Обращусь в банк",
    "Вы мошенники", "не могу отключить подписку", "Как отписаться? И как создать видео?",
    "Как отключить подписку? Передумала", "отключить", "отписаться от рассылки",
    "за что списали деньги без моего разрешения?", "списали деньги", "/start",
])
def test_never_auto(text):
    assert renewal.match(text) is None


def test_debounce_and_button(api, clock):
    connect()
    enable_auto(api)
    incoming(text="Здравствуйте! Хочу")
    clock(299)
    incoming(2, text="отменить подписку")
    clock(299)
    assert not business(api)
    incoming(2, text="отменить подписку")  # redelivery
    clock(1)
    desk.dispatch_due()
    msg, = business(api)
    assert msg["caption"] == renewal.STANDARD and msg["photo"] == "approved-photo"
    assert msg["reply_parameters"] == {"message_id":2, "allow_sending_without_reply":False}
    assert msg["reply_markup"]["inline_keyboard"] == [[{
        "text":"🛡 Отключить автопродление","url":"https://t.me/soulneuro_ai/Studio?startapp=v_sub"}]]
    incoming(3, text="Почему списали деньги?")
    assert api[-1][1]["chat_id"] == "42"
    clock(300)
    assert len(business(api)) == 1


@pytest.mark.parametrize("event", ["refund", "earlier", "edit", "delete", "disconnect", "rights",
                                   "off", "draft", "manual", "media", "forward", "late", "close",
                                   "unknown", "timeout", "bot", "owner"])
def test_veto(api, clock, event):
    connect()
    enable_auto(api)
    incoming(text="Здравствуйте")
    incoming(2, text="Почему списали деньги?")
    clock(299)
    if event == "refund":
        incoming(3, text="Верните деньги!")
        assert "Верните деньги!" in api[-1][1]["text"] and api[-1][1]["chat_id"]=="42"
    elif event in ("edit", "earlier"):
        incoming(2 if event=="edit" else 1, text="Возврат", edited=True)
    elif event == "delete":
        bot.handle({"deleted_business_messages":{"business_connection_id":"c1",
                   "chat":{"id":91},"message_ids":[1]}})
    elif event == "disconnect":
        connect(enabled=False)
    elif event == "rights":
        connect(reply=False)
    elif event in ("off","draft"):
        say("/support")
        click(button(api,"Пауза" if event == "off" else "Только черновики"))
    elif event in ("manual","close"):
        say("/support")
        click(button(api,"<name>"))
        click(button(api,"Изменить" if event=="manual" else "Закрыть без ответа"))
    elif event == "media":
        incoming(3, text="", sticker={})
    elif event == "forward":
        incoming(3, text="Отмените подписку", forward_origin={})
    elif event == "late":
        clock(301)
    elif event == "unknown":
        incoming(3, text="передумала")
    elif event == "timeout":
        db.set_state("tg_owner","")
    elif event == "bot":
        incoming(3, sender_business_bot={"id":123})
    else:
        incoming(3, **{"from":{"id":42}}, text="")
    clock(1)
    clock(299)
    assert not business(api)
    assert desk.poll_timeout() == 50


def test_per_dialog_limit_survives_reconnect(api, clock):
    connect()
    enable_auto(api)
    incoming(text="Почему списали деньги?")
    clock(300)
    assert business(api)[0]["caption"] == renewal.BILLING
    connect(conn="new")
    enable_auto(api)
    incoming(2, text="Как отписаться?", conn="new")
    incoming(3, who=92, text="Как отписаться?", conn="new")
    clock(300)
    assert [m["chat_id"] for m in business(api)] == [91,92]
    clock(86400)
    incoming(4, text="Как отписаться?", conn="new")
    clock(300)
    assert [m["chat_id"] for m in business(api)] == [91,92,91]


def test_ambiguous_auto_delivery(api, clock, monkeypatch):
    connect()
    enable_auto(api)
    real = bot._call
    def fail(method, **params):
        result = real(method, **params)
        if params.get("business_connection_id"):
            raise TimeoutError
        return result
    monkeypatch.setattr(bot, "_call", fail)
    incoming(text="Почему списали деньги?")
    clock(300)
    assert "Доставку подтвердить" in api[-1][1]["text"]
    incoming(2, text="Как отписаться?")
    clock(300)
    assert len(business(api)) == 1



def test_greeting_then_later_cancellation(api, clock):
    connect()
    enable_auto(api)
    api.clear()
    incoming(text="Добрый день!")
    clock(300)
    assert not api
    incoming(2, text="Как отключить автопродление подписки?")
    clock(300)
    assert len(business(api)) == 1


def test_new_message_wins_at_deadline(api, clock):
    connect()
    enable_auto(api)
    incoming(text="Отмените подписку")
    with desk.database() as c:
        c.execute("UPDATE support_chats SET deadline=?", (time.time(),))
    assert desk.poll_timeout() == 0
    incoming(2, text="И верните деньги")
    desk.dispatch_due()
    assert not business(api)
    assert api[-1][1]["chat_id"]=="42"


def test_legacy_schema_preserves_open_cards(api, clock):
    connect()
    incoming(text="Нужна помощь")
    with desk.database() as c:
        c.execute("ALTER TABLE support_chats DROP COLUMN deadline")
    desk.configure(ME)
    with desk.database() as c:
        row = c.execute("SELECT * FROM support_chats").fetchone()
        assert row["deadline"] == 0 and row["excerpt"] == "Нужна помощь"
    clock(300)
    assert not business(api)


def upload(uid=42, **kwargs):
    say("", uid, caption="/support_photo", photo=[
        {"file_id":"full", "width":664, "height":1280},
        {"file_id":"small", "width":100, "height":200}], **kwargs)


@pytest.mark.parametrize("text,caption", [("Как отписаться?",renewal.STANDARD),
                                           ("Почему списали деньги?",renewal.BILLING)])
def test_one_photo_reply(api, clock, text, caption):
    connect()
    enable_auto(api)
    upload()
    assert api[-2][0]=="sendPhoto" and api[-2][1]["chat_id"]=="42" and not business(api)
    assert desk.diagnostics()["photo_ready"] and "full" not in str(desk.diagnostics())
    incoming(text=text)
    clock(299)
    assert not business(api)
    clock(1)
    msg, = business(api)
    assert ("sendPhoto",msg) in api
    assert msg == dict(chat_id=91,business_connection_id="c1",caption=caption,photo="full",
                       reply_parameters={"message_id":1,"allow_sending_without_reply":False},
                       reply_markup={"inline_keyboard":[[{"text":"🛡 Отключить автопродление",
                                    "url":"https://t.me/soulneuro_ai/Studio?startapp=v_sub"}]]})


def test_missing_photo_handoff_and_manual_send(api, clock):
    connect()
    enable_auto(api)
    db.set_state(desk._photo_key("42","42"), "")
    assert not desk.diagnostics()["photo_ready"]
    incoming(text="Отмените подписку")
    clock(300)
    assert not business(api) and "/support_photo" in api[-1][1]["text"]
    action = button(api,"Отправить")
    click(action)
    assert not business(api)
    say("/support_photo",reply_to_message={"from":{"id":42},"chat":{"id":42},
                                          "photo":[{"file_id":"original"}]})
    assert not business(api)
    click(action)
    click(action)
    msg, = business(api)
    assert msg["photo"]=="original" and msg["caption"]==renewal.STANDARD


def test_photo_scope(api, clock):
    connect()
    enable_auto(api)
    upload(345)
    upload(int(bot.SECONDARY_ID))
    upload(media_group_id="album")
    incoming(text="",caption="/support_photo",photo=[{"file_id":"client"}])
    say("/support_photo",reply_to_message={"from":{"id":111},"chat":{"id":42},
                                          "photo":[{"file_id":"other"}]})
    assert desk._photo(desk._link("42")) == "approved-photo"
    connect(int(bot.SECONDARY_ID),"second")
    upload(int(bot.SECONDARY_ID))
    assert desk._photo(desk._link(bot.SECONDARY_ID)) == "full"
    assert desk._photo(desk._link("42")) == "approved-photo"
    assert not business(api)


def test_failed_photo_no_plain_text_fallback(api, clock, monkeypatch):
    connect()
    enable_auto(api)
    real = bot._call
    def fail(method, **params):
        if method=="sendPhoto":
            real(method, **params)
            raise TimeoutError
        return real(method, **params)
    monkeypatch.setattr(bot, "_call", fail)
    upload()
    assert desk._photo(desk._link("42"))=="approved-photo"
    incoming(text="Как отписаться?")
    clock(300)
    clock(300)
    msg, = business(api)
    assert msg["photo"]=="approved-photo" and "text" not in msg
