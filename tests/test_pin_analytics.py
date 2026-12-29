import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import pytest

from pinbot import db, miniapp, stats, telegram_bot as tg


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-bot")
    monkeypatch.setenv("TG_CLAIM_CODE", "unit")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://example.org")
    monkeypatch.setenv("ADMIN_SECRET", "fake-only-for-tests-never-used-in-url")
    db.set_state("tg_owner", json.dumps({"id": "42", "code": "unit"}))
    monkeypatch.setattr(stats, "load_config", lambda: {
        "accounts": [{"id":"test", "composio_account":"unit"}], "timezone":"UTC"})
    with db.conn() as c:
        for i in range(1,4):
            c.execute("INSERT INTO posts(account_id,board,pin_id,status,created_at) VALUES(?,?,?,'posted',?)",
                      ("test", f"board{i}", str(i), time.time()))


def test_partial_is_not_zero(local):
    assert stats._metrics({}) == dict.fromkeys(stats.COUNTERS)
    m = stats._metrics({"pin_metrics":{"90d":{"IMPRESSION":"2","SAVE":0},
                                     "lifetime_metrics":{"impression":10,"PIN_CLICK":1}}})
    assert m == {"impressions":10, "saves":0, "clicks":1, "outbound":None}
    assert stats.summarize([m,stats._metrics({})])["ctr"] is None


def test_pagination_all_boards_and_unmatched(local,monkeypatch):
    def fetch(acc,tool,args):
        assert tool=="PINTEREST_LIST_PINS"
        assert "board_id" not in args
        if not args.get("bookmark"):
            return {"response_data":{"items":[{"id":"1","pin_metrics":{"IMPRESSION":4,"OUTBOUND_CLICK":0}}],
                                     "bookmark":"more"}}
        return {"items":[{"id":"2","pin_metrics":{"impression":0}},
                         {"id":"3"},{"id":"x","pin_metrics":{"impression":9000}}]}
    monkeypatch.setattr(stats.cp,"_run",fetch)
    assert stats.refresh()==2
    summary=stats.report()["published_7d"]
    assert (summary["pins"],summary["measured"],summary["impressions"],summary["ctr"])==(3,2,4,0)
    assert summary["clicks"] is None
    assert len(stats.csv_text().splitlines())==4
    assert stats.by("board")[0]["pins"]==1


def test_board_fallback_and_legacy_data(local,monkeypatch):
    db.set_state("board_id:test:board2","222")
    with db.conn() as c:
        stats._tables(c)
        c.execute("INSERT INTO metrics VALUES('1',50,0,0,0,1)")
    monkeypatch.setattr(stats.cp,"_run",lambda a,t,q:{"items":[{"id":"2","pin_metrics":{"IMPRESSION":10}}]}
                         if q.get("board_id")=="222" else {"items":[]})
    assert stats.refresh()==1
    assert stats.report()["published_7d"]["impressions"]==60
    assert stats.report()["published_7d"]["outbound"] is None


def test_failures_preserve_snapshot(local,monkeypatch):
    monkeypatch.setattr(stats.cp,"_run",lambda *a:{"items":[{"id":"1","pin_metrics":{"impression":42}}]})
    stats.refresh()
    old=db.get_state("stats_updated")
    monkeypatch.setattr(stats.cp,"_run",lambda *a:{"items":[{"id":"1"}]})
    with pytest.raises(RuntimeError):
        stats.refresh()
    assert db.get_state("stats_updated")==old and db.get_state("stats_error")
    assert stats.summarize(stats.rows())["impressions"]==42


def signed(uid=42,age=0):
    fields={"user":json.dumps({"id":uid}),"auth_date":str(int(time.time())-age),"query_id":"test"}
    check="\n".join(f"{k}={fields[k]}" for k in sorted(fields))
    key=hmac.new(b"WebAppData",b"test-bot",hashlib.sha256).digest()
    fields["hash"]=hmac.new(key,check.encode(),hashlib.sha256).hexdigest()
    return urlencode(fields)


def test_owner_only(local):
    raw=signed()
    assert miniapp.authorized(raw)
    for invalid in ("",signed(43),signed(age=930),signed(age=-100),raw+"&user=other",raw.replace("42","43")):
        assert not miniapp.authorized(invalid)


def test_private_button(local,monkeypatch):
    sent=[]
    monkeypatch.setattr(tg,"_call",lambda m,**kw:sent.append(kw))
    for command in ["/dashboard","/settings","/stats"]:
        tg._command("42",command)
        assert sent[-1]["reply_markup"]["inline_keyboard"][0][0]["web_app"]["url"]=="https://example.org/mini?tab=analytics"
        assert "fake-only" not in str(sent)


def test_app_routes(local):
    from pinbot import server
    from starlette.testclient import TestClient
    # Do not start the production scheduler or the polling loop.
    app=server.mcp.streamable_http_app(streamable_http_path="/mcp",host="0.0.0.0")
    client=TestClient(app)
    assert client.get("/mini").status_code==200
    assert client.get("/mini/app.js").status_code==200
    assert client.post("/mini/data").status_code==403
    assert client.post("/mini/data",headers={"X-Telegram-Init-Data":signed(43)}).status_code==403
    response=client.post("/mini/data",headers={"X-Telegram-Init-Data":signed()})
    assert response.status_code==200
    assert "no-store" in response.headers["cache-control"]
    assert "ADMIN_SECRET" not in response.text and len(response.json()["pins"])==3
    assert "Прочерк" in server._dashboard_html()


def test_real_zero_survives_partial_update(local, monkeypatch):
    raw = {"impression": 0, "save": 0}
    monkeypatch.setattr(stats.cp, "_run", lambda *a: {"items":[{"id":"1","pin_metrics":raw}]})
    stats.refresh()
    raw.clear()
    raw["pin_click"] = 1
    stats.refresh()
    assert stats.report()["published_7d"]["saves"] == 0


def test_feed_authorization(local,monkeypatch):
    from pinbot import server, videos
    from starlette.testclient import TestClient
    client=TestClient(server.mcp.streamable_http_app(streamable_http_path="/mcp",host="0.0.0.0"))
    headers={"X-Telegram-Init-Data":signed()}
    url="/mini/trends"
    change={"id":"@publicchannel","action":"channel","value":True}
    for bad in ["", signed(age=1600), signed(43)]:
        assert client.post(url,headers={"X-Telegram-Init-Data":bad},json=change).status_code==403
    assert not videos.channels()
    assert client.post(url,headers=headers,json=change).status_code==200
    assert client.post(url,headers=headers,json=dict(change,action="post")).status_code==400
    assert client.post(url,headers=headers,content="x"*2000).status_code==400
    assert client.post(url,headers=headers).json()["channels"]==["publicchannel"]
    sent=[]
    monkeypatch.setattr(tg,"_call",lambda m,**kw:sent.append(kw))
    tg._command("42","/trends")
    assert sent[-1]["reply_markup"]["inline_keyboard"][0][0]["web_app"]["url"].endswith("?tab=trends")


def test_shared_partners(local, monkeypatch):
    from pinbot import crm, server
    from starlette.testclient import TestClient
    client = TestClient(server.mcp.streamable_http_app(streamable_http_path="/mcp",host="0.0.0.0"))
    for path in ("/", "/mini", "/mini/"):
        page = client.get(path)
        assert page.status_code == 200 and 'id="partners"' in page.text
    def call(uid=42, change=None, path="/mini/partners", age=0):
        return client.post(path, headers={"X-Telegram-Init-Data":signed(uid, age)}, json=change)
    extra = int(tg.SECONDARY_ID)
    assert call(extra).status_code == 403
    db.set_state("tg_me", "AI_helppbot")
    tg._bind_workspace({"username":"AI_helppbot"})
    new = dict(action="new",tg="@example_one",ig="https://instagram.com/demo.profile/",stage=0)
    for path in ("/mini/partners", "/mini/overview", "/mini/trends", "/mini/data"):
        assert call(43, new, path).status_code == 403
        assert call(extra, new, path, 920).status_code == 403
    assert not call().json()["items"]
    for change in ([], {}, dict(new,stage=True),dict(new,stage=8),dict(new,tg="<script>"),
                   dict(new,ig="https://instagram.com/reel/123"),dict(new,tg="a"*3000)):
        assert call(extra,change).status_code==400
    result = call(extra,new)
    assert "no-store" in result.headers["cache-control"]
    r = result.json()["items"][0]
    assert set(r)=={"tg","ig","stage","id","rev","due","task"}
    assert r["tg"]=="example_one" and r["due"]==result.json()["tomorrow"]+36000
    assert call().json()["items"]==[r] and crm.select("42",r["id"])["ig"]=="demo.profile"
    assert call(extra,dict(new,tg="@EXAMPLE_ONE",ig="other")).status_code==409
    assert call(extra,path="/mini/overview").json()["contacts"]==1
    sent=[]
    monkeypatch.setattr(tg,"_call",lambda m,**kw:sent.append(kw))
    tg._command("42","/deal @example_one")
    assert call(extra,dict(r,action="delete")).json()=={"error":"stale"}
    def act(action,**values):
        row=call().json()["items"][0]
        return call(extra,dict(row,action=action,**values)).json()["items"]
    assert act("edit",tg="demo_two",stage=1)[0]["due"] is None
    assert act("schedule",task=2,when="2039-10-12T08:13")[0]["task"]==2
    assert act("later")[0]["due"]==result.json()["tomorrow"]+36000
    assert act("done")[0]["due"] is None
    assert act("delete")==[]
    db.set_state("tg_owner",json.dumps({"id":"99","code":"unit"}))
    assert call(extra).status_code==call(42).status_code==403


def test_private_menus(local,monkeypatch):
    from pinbot import crm
    extra = int(tg.SECONDARY_ID)
    sent, menus = [], {}
    def fake(method,**kw):
        if method=="getChatMenuButton":
            return menus.get(kw["chat_id"],{})
        if method=="setChatMenuButton":
            menus[kw["chat_id"]]=kw["menu_button"]
        if method=="getMyCommands":
            return []
        if method in ("sendMessage","editMessageText"):
            sent.append(kw)
        return True
    monkeypatch.setattr(tg,"_call",fake)
    monkeypatch.setattr(tg,"_waiting",{})
    monkeypatch.setattr(crm,"forms",{})
    db.set_state("tg_me", "AI_helppbot")
    tg._bind_workspace({"username":"AI_helppbot"})
    def say(uid,text):
        tg.handle({"message":{"chat":{"type":"private","id":uid},"from":{"id":uid},"text":text}})
    say(55,"/menu")
    assert not sent
    say(extra,"/start")
    assert menus[str(extra)]["web_app"]["url"]=="https://example.org/mini"
    rows=sent[-1]["reply_markup"]["inline_keyboard"]
    assert [b["text"] for row in rows for b in row]==[tg.B_PIN,tg.B_PARTNERS,tg.B_TRENDS,tg.B_APP,
        "☀️ Мой день","🧠 Второй мозг","🔎 Конкуренты","💬 Поддержка",tg.B_MAIN]
    assert rows[1][1]["web_app"]["url"]=="https://example.org/mini"
    say(42,"/new")
    say(extra,"/new @hello_demo instagram.com/example.one")
    assert tg._waiting=={"42":"crm"} and sent[-1]["chat_id"]==str(extra)
    say(42,"/summary")
    assert "Контакты · 1" in sent[-1]["text"]
    say(extra,"/partners")
    assert "tab=partners" in str(sent[-1]["reply_markup"])
    say(extra,"/find hello_demo")
    assert "@hello_demo" in sent[-1]["text"]
    assert crm.select("42",1)["stage"]==0
    say(extra,"/talk @hello_demo")
    assert crm.select("42",1)["stage"]==1
    with crm.database() as c:
        assert [row["owner"] for row in c.execute("SELECT owner FROM crm_daily")]==["42"]
    say(extra,"/pinterest")
    assert "ui:pause" in str(sent[-1]["reply_markup"])
    assert "ui:videos" not in str(sent[-1]["reply_markup"])
    assert all("fake-only" not in str(item) for item in sent)



def test_home_agenda(local, monkeypatch):
    from pinbot import crm, server
    from starlette.testclient import TestClient
    import datetime as dt

    fixed = dt.datetime(2026, 12, 31, 23, 55, tzinfo=crm.ZONE)
    monkeypatch.setattr(crm, "now", lambda: fixed)
    day = crm.stamp(fixed.date(), 0)
    with crm.database() as c:
        for i, delta in enumerate([86400, 36000, -1, 0, 0, 86399]):
            key = crm.insert(c, "42", f"person_{i}", f"studio_{i}", 0)
            c.execute("UPDATE crm_contacts SET due=? WHERE id=?", (day + delta, key))
        crm.insert(c, "42", "no_tasks", "no.tasks", 3)
        other = crm.insert(c, "43", "other_user", "other.profile", 0)
        c.execute("UPDATE crm_contacts SET due=? WHERE id=?", (day - 86400, other))
    client = TestClient(server.mcp.streamable_http_app(streamable_http_path="/mcp", host="0.0.0.0"))
    image = client.get("/mini/jarvis.webp")
    assert image.status_code == 200 and image.content[8:12] == b"WEBP"
    page = client.get("/mini")
    assert "img-src 'self'" in page.headers["Content-Security-Policy"]
    assert client.post("/mini/overview").status_code == 403
    headers = {"X-Telegram-Init-Data": signed()}
    result = client.post("/mini/overview", headers=headers)
    assert "no-store" in result.headers["cache-control"]
    d = result.json()
    assert d["contacts"] == 7 and d["scheduled"] == 6
    assert (d["overdue"], d["today"], d["tomorrow"]) == (1, 4, day + 86400)
    assert [r["tg"] for r in d["agenda"]] == ["person_2", "person_3", "person_4", "person_1"]
    for row, action in zip(d["agenda"], ("done", "later")):
        change = dict(id=row["id"], rev=row["rev"], action=action)
        assert client.post("/mini/partners", headers=headers, json=change).status_code == 200
        assert client.post("/mini/partners", headers=headers, json=change).status_code == 409
    updated = client.post("/mini/overview", headers=headers).json()
    assert updated["overdue"] == 0 and updated["today"] == 3
    assert updated["agenda"][0]["tg"] == "person_4"
