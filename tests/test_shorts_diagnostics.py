"""Read-only, account-scoped checks with synthetic provider responses."""

import datetime as dt
import json
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from pinbot import db
from pinbot import shorts_diagnostics as diag
from pinbot import shorts_queue as queue
from pinbot import telegram_bot as tg
from pinbot import youtube_api as yt


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        ("quotaExceeded", "youtube_quota"),
        ("invalid_grant", "invalid_grant"),
        ("Request had insufficient authentication scopes", "scope"),
        ("userRateLimitExceeded", "rate_limit"),
        ("Connection timed out", "timeout"),
        ("SERVICE_DISABLED", "api_disabled"),
        ("Insufficient credits", "billing"),
        ('{"error":{"code":403,"message":"Forbidden"}}', "forbidden"),
        ("secret email@example.test", "unclassified"),
    ],
)
def test_redaction(raw, reason):
    data = diag.classify(raw)
    assert data["reason"] == reason
    assert "secret" not in json.dumps(data)
    if "403" in raw:
        assert data["http"] == 403


@pytest.fixture
def scenario(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setattr(tg, "owner", lambda: "42")
    monkeypatch.setattr(queue, "dry_run", lambda: False)
    api = Mock()
    monkeypatch.setattr(yt, "client", Mock(return_value=api))
    queue.settings("42")
    now = int(time.time())
    with queue.database() as c:
        c.execute(
            "UPDATE yt_settings SET uid='test-user', ca='test-binding', channel=? WHERE owner='42'",
            ("UC" + "a" * 22,),
        )
        for i in range(3):
            c.execute(
                """INSERT INTO yt_jobs(id,owner,channel,state,reason,changed,due)
                VALUES(?,'42',?,'failed','provider',?,?)""",
                (str(i), "UC" + "a" * 22, now - 86400 * i - 10, now - 86400 * i - 13),
            )
        c.execute(
            """INSERT INTO yt_jobs(id,owner,channel,state,changed,due)
                 VALUES('next','42',?,'queued',?,?)""",
            ("UC" + "a" * 22, now - 4000, now + 14400),
        )
    api.connected_accounts.list.return_value.items = [
        SimpleNamespace(id="test-binding", user_id="test-user", status="ACTIVE", status_reason=None)
    ]
    api.logs.search.return_value.logs = [
        SimpleNamespace(
            id=str(i),
            message="sensitive: example",
            status="failed",
            timestamp=dt.datetime.fromtimestamp(now - 86400 * i - 11, dt.UTC),
        )
        for i in range(3)
    ]
    api.logs.get.return_value = SimpleNamespace(
        message="sensitive", data={"error": {"code": 403, "reason": "quotaExceeded"}}
    )
    api.tools.execute.return_value = {
        "successful": False,
        "error": "sensitive",
        "data": {"status_code": 401, "error": "invalid_grant"},
    }
    return api


def test_diagnostics(scenario):
    before = queue.status("42")
    diag.check()
    diag.check()
    after = queue.status("42")
    assert before["next_msk"] == after["next_msk"] and before["counts"] == after["counts"]
    assert before["diagnosis"] is None
    data = after["diagnosis"]
    assert data["connection"]["state"] == "ACTIVE"
    assert data["channel_check"] == {"reason": "invalid_grant", "http": 401, "signals": ["invalid_grant"]}
    assert data["history"] == [{"reason": "youtube_quota", "http": 403, "signals": ["quotaExceeded"]}] * 3
    assert all(
        term not in json.dumps(data) for term in ("test-binding", "test-user", "sensitive", "email")
    )
    assert not queue.status("99")["diagnosis"]
    assert (
        scenario.tools.execute.call_count == 1
        and scenario.tools.execute.call_args.args[0] == "YOUTUBE_LIST_CHANNELS"
    )
    assert scenario.logs.search.call_args.kwargs["filters"] == [
        {"field": "connected_account_id", "operator": "==", "value": "test-binding"},
        {"field": "tool_slug", "operator": "==", "value": "YOUTUBE_LIST_CHANNELS"},
    ]


def test_current_success_and_logs_unavailable(scenario):
    scenario.logs.search.side_effect = RuntimeError("HTTP 403 Forbidden sensitive")
    scenario.tools.execute.return_value = {
        "successful": True,
        "data": {"items": [{"id": "UC" + "a" * 22}]},
    }
    diag.check()
    data = queue.status("42")["diagnosis"]
    assert data["channel_check"] == {"reason": "ok"}
    assert data["log_search"] == {"reason": "forbidden", "http": 403}


def test_skip_without_failure_or_paused(scenario):
    with queue.database() as c:
        c.execute("UPDATE yt_settings SET paused=1")
    diag.check()
    with queue.database() as c:
        c.execute("UPDATE yt_settings SET paused=0")
        c.execute("UPDATE yt_jobs SET reason='download' WHERE state='failed'")
    diag.check()
    assert not yt.client.called
