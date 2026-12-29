"""Offline owner, billing guard and video delivery tests."""
import json
from unittest.mock import Mock
from urllib.parse import urlencode
import time
import hashlib
import hmac
import httpx
import pytest
from starlette.testclient import TestClient
from pinbot import db, gemini as g, soul_video as s, telegram_bot as tg

FAKE="test-only-no-real-credentials-0000"


def headers(uid=7, age=0):
    fields={"user":json.dumps({"id":uid}),"auth_date":str(int(time.time())-age)}
    key=hmac.digest(b"WebAppData",b"offline",hashlib.sha256)
    check="\n".join(f"{k}={v}" for k,v in sorted(fields.items()))
    fields["hash"]=hmac.new(key,check.encode(),hashlib.sha256).hexdigest()
    return {"X-Telegram-Init-Data":urlencode(fields)}


@pytest.fixture
def local(tmp_path,monkeypatch):
    monkeypatch.setenv("ADMIN_SECRET","temporary-test-fixture-123456")
    from pinbot import server
    monkeypatch.setattr(db,"DATA",tmp_path)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN","offline")
    monkeypatch.setenv("TG_CLAIM_CODE","unit")
    monkeypatch.setenv("PUBLIC_BASE_URL","https://example.org")
    db.set_state("tg_owner",json.dumps({"id":"7","code":"unit"}))
    db.set_state("tg_me","AI_helppbot")
    tg._bind_workspace({"username":"AI_helppbot"})
    monkeypatch.setattr(tg,"_call",Mock())
    monkeypatch.setattr(s,"_pending",{})
    monkeypatch.setattr(s,"_busy",set())
    monkeypatch.setattr(s,"_last_error","")
    monkeypatch.setattr(g,"_last_setup",None)
    monkeypatch.setattr(g.httpx,"request",Mock(return_value=httpx.Response(200,json={
       "name":"models/"+g.MODEL,"supportedGenerationMethods":["generateContent"]})))
    return TestClient(server.mcp.streamable_http_app(streamable_http_path="/mcp",host="0.0.0.0"))


def test_private_form_and_credential_lifecycle(local):
    path="/mini/gemini"
    assert local.get(path).status_code==200 and "no-store" in local.get(path).headers["cache-control"]
    assert local.get(path+".js").status_code==200
    payload=dict(action="save",key=FAKE,free=True)
    for auth in ({},headers(8),headers(7,1000),headers(int(tg.SECONDARY_ID))):
        assert local.post(path,json=payload,headers=auth).status_code==403
    assert local.post(path,json=dict(payload,free=False),headers=headers()).status_code==400
    g.httpx.request.assert_not_called()
    res=local.post(path,json=payload,headers=headers())
    assert res.json()["connected"] and FAKE not in res.text
    assert g.httpx.request.call_args.args==("GET",g.ENDPOINT)
    assert g.httpx.request.call_args.kwargs["headers"]=={"x-goog-api-key":FAKE}
    assert g.credential("7")==FAKE and g.credential("8") is None
    assert g._file().stat().st_mode & 0o777==0o600
    g.httpx.request.return_value=httpx.Response(403,text="error "+FAKE)
    res=local.post(path,json=dict(payload,key=FAKE+'x'),headers=headers())
    assert res.status_code==400 and FAKE not in res.text and g.credential("7")==FAKE
    assert g.setup_status()=={"code":"access","http":403}
    assert not local.post(path,json={"action":"remove"},headers=headers()).json()["connected"]
    assert g.setup_status() is None
    assert not g._file().exists()


@pytest.mark.parametrize("status,reason,message,code",[
    (400,"","User location is not supported for the API use.","region"),
    (400,"API_KEY_INVALID","","key"),
    (400,"unknown","Resource allocation error","check"),
    (401,"","","key"),
    (403,"FREE_TIER_VERIFICATION_REQUIRED","Your project has been denied access","verify"),
    (403,"FREE_TIER_UNAVAILABLE","","free_unavailable"),
    (403,"","Your API key was reported as leaked. Please use another API key.","leaked"),
    (403,"API_KEY_HTTP_REFERRER_BLOCKED","","app"),
    (403,"API_KEY_IP_ADDRESS_BLOCKED","","ip"),
    (403,"API_KEY_SERVICE_BLOCKED","","service"),
    (403,"SERVICE_DISABLED","","disabled"),
    (403,"CONSUMER_SUSPENDED","","project"),
    (403,"IAM_PERMISSION_DENIED","","permissions"),
    (403,"BILLING_DISABLED","","billing"),
    (403,{"unexpected":FAKE},"","access"),
    (404,"","","model"),
    (429,"","","quota"),
    (503,"","","provider"),
])
def test_safe_connection_diagnostic(local,status,reason,message,code):
    success=g.httpx.request.return_value
    error={"message":message+" "+FAKE,"details":[None,{"reason":reason,"metadata":{"key":FAKE}}]}
    g.httpx.request.return_value=httpx.Response(status,json={"error":error})
    payload=dict(action="save",key=FAKE,free=True)
    res=local.post("/mini/gemini",json=payload,headers=headers())
    assert res.status_code==400 and FAKE not in res.text and not g._file().exists()
    assert res.json()["diagnostic"]==g.setup_status()=={"code":code,"http":status}
    assert res.json()["message"]==g.ERRORS[code]
    assert g.httpx.request.call_count==1 and g.httpx.request.call_args.args==("GET",g.ENDPOINT)
    g.httpx.request.return_value=success
    assert local.post("/mini/gemini",json=payload,headers=headers()).json()["connected"]
    assert g.setup_status() is None


def test_gemini_media_and_rules(local):
    g.save("7",FAKE)
    answer=dict(prompt_en="Use @Image1.",observation_ru="Поворот",sources_ru="Лицо с фото",question_ru="")
    g.httpx.request.return_value=httpx.Response(200,json={"candidates":[{"finishReason":"STOP",
        "content":{"parts":[{"thought":True,"text":"hidden"},{"text":json.dumps(answer)}]}}]})
    assert g.analyze("7",b"mp4","photo","SOUL","комната")==answer
    method,url=g.httpx.request.call_args.args
    body=g.httpx.request.call_args.kwargs["json"]
    assert method=="POST" and url==g.ENDPOINT+":generateContent" and FAKE not in str(body)
    assert body["contents"][0]["parts"][0]["inlineData"]=={"mimeType":"video/mp4","data":"bXA0"}
    assert "Звуковая дорожка тебе не передана" not in g.instructions()
    assert "SOUL Video Handbook" in g.instructions()


def test_quota_stops_without_rerouting(local,monkeypatch):
    g.save("7",FAKE)
    g.httpx.request.return_value=httpx.Response(429,text=FAKE)
    monkeypatch.setattr(s,"rpc",Mock())
    monkeypatch.setattr(s,"download",lambda key:b"clip")
    monkeypatch.setattr(g,"prepare",lambda data:b"reencoded")
    s.process("7","7","file","task","reference",True)
    assert s._last_error=="quota" and FAKE not in str(tg._call.call_args)
    s.rpc.assert_not_called()
    assert g.httpx.request.call_count==2


def test_provider_is_pinned_before_confirmation(local,monkeypatch):
    g.save("7",FAKE)
    tg._command("7","/gemini")
    assert "/mini/gemini" in str(tg._call.call_args) and FAKE not in str(tg._call.call_args)
    s.offer("7",{"file_id":"clip"},"","nonce")
    s.click("7","choose:nonce",None)
    assert "Gemini" in tg._call.call_args.kwargs["text"]
    choice="photo:"+s._pending["7"][0]
    g._file().unlink()
    fake=Mock()
    monkeypatch.setattr(s.threading,"Thread",fake)
    s.click("7",choice,None)
    fake.assert_not_called()
    assert "изменились" in tg._call.call_args.kwargs["text"]



def test_device_owner_only(local,monkeypatch):
    rpc=Mock(return_value={"state":"idle"})
    monkeypatch.setattr(s,"rpc",rpc)
    path="/mini/codex"
    for suffix in ("",".js"):
        page=local.get(path+suffix)
        assert page.status_code==200 and "no-store" in page.headers["cache-control"]
    tg._command("7","/codex")
    assert "/mini/codex" in str(tg._call.call_args)
    tg._command(str(tg.SECONDARY_ID),"/codex")
    assert "/mini/codex" not in str(tg._call.call_args)
    for auth in ({},headers(8),headers(7,1000),headers(int(tg.SECONDARY_ID))):
        for action in ("start","status","cancel"):
            assert local.post(path,headers={**auth,"X-Device-Action":action}).status_code==403
    for action in ("","login","exec"):
        assert local.post(path,headers={**headers(),"X-Device-Action":action}).status_code==400
    rpc.assert_not_called()


def test_device_scope(local,monkeypatch):
    path="/mini/codex"
    rpc=Mock(return_value={"state":"pending","code":"TEST-ONLY","secret":FAKE})
    monkeypatch.setattr(s,"rpc",rpc)
    def post(action):
        return local.post(path,headers={**headers(),"X-Device-Action":action},
                          json={"cmd":FAKE,"url":"https://example.test"})
    result=post("start")
    assert result.json()=={"state":"pending","code":"TEST-ONLY"}
    assert "no-store" in result.headers["cache-control"]
    rpc.assert_called_once_with({"device":"start"},32)
    assert post("status").json()=={"state":"pending"}
    rpc.return_value["code"]="<not-valid>"
    assert post("start").json()=={"state":"unavailable"}
    rpc.return_value["state"]="ready"
    assert post("status").json()=={"state":"ready"}
    rpc.return_value["state"]="idle"
    assert post("cancel").json()=={"state":"idle"}
    rpc.side_effect=s.Problem("busy")
    assert post("start").json()=={"state":"busy"}
    rpc.side_effect=OSError(FAKE)
    assert post("status").json()=={"state":"unavailable"}



@pytest.mark.parametrize("reason",["network","http_403","http_429","http_503","tls","disabled","expired","protocol","timeout"])
def test_worker_failure_is_safe(local,monkeypatch,reason):
    rpc=Mock(return_value={"state":"unavailable","reason":reason,"code":FAKE})
    monkeypatch.setattr(s,"rpc",rpc)
    h={**headers(),"X-Device-Action":"start"}
    result=local.post("/mini/codex",headers=h)
    assert result.status_code==503 and result.json()=={"state":"unavailable","reason":reason}
    rpc.return_value["state"]="idle"
    status=s.diagnostics()
    assert status["login_error"]==reason and status["worker"]=="login" and FAKE not in str(status)
    rpc.return_value["reason"]=FAKE
    assert s.diagnostics()["login_error"] is None
    assert FAKE not in local.post("/mini/codex",headers=h).text

