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
        assert sent[-1]["reply_markup"]["inline_keyboard"][0][0]["web_app"]["url"]=="https://example.org/mini"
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
