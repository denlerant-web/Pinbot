"""Simulate the two active account plans without running any publishing code."""
import datetime as dt
import json
import time
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from pinbot import db, pipeline as p, settings


@pytest.fixture
def plan(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setattr(settings, "ROOT", Path(__file__).resolve().parents[1])
    db.set_state("accounts_extra", json.dumps([
        {"id": "adelneuro", "max_per_day": 15}, {"id": "future", "max_per_day": 15}
    ]))
    for name in ("alice_neuro", "adelneuro"):
        db.set_state("cap_from:" + name, "2026-12-20")
    db.set_state("limit:alice_neuro", 100)
    db.set_state("limit:adelneuro", 15)
    return settings.load_config()["accounts"]


def record(acc, now):
    with db.conn() as c:
        c.execute("INSERT INTO posts(account_id, status, created_at) VALUES (?, 'posted', ?)",
                  (acc["id"], now.timestamp()))


def test_targets_and_controls(plan):
    alice, adel, other = plan
    assert [p.daily_limit(a) for a in plan] == [50, 50, 8]
    assert [p.night_count(a) for a in plan] == [0, 0, 0]
    assert [a["repins_per_day"] for a in plan] == [5, 3, 3]
    assert alice["sources"] == ["alisseneuro"] and adel["sources"] == ["soul_neuro"]
    db.set_state(settings.limit_key(adel), 32)
    db.set_state("limit:alice_neuro", 0)
    assert [p.daily_limit(a) for a in settings.load_config()["accounts"]] == [0, 32, 8]


@pytest.mark.parametrize("index", [0, 1])
def test_full_day_with_jitter(plan, index):
    acc = plan[index]
    now = dt.datetime(2026, 12, 26, tzinfo=ZoneInfo("Europe/Moscow"))
    dates = []
    while now.day == 26:
        if p.is_due(acc, now):
            dates.append(now)
            record(acc, now)
        now += dt.timedelta(seconds=180+now.minute % 31)
    assert len(dates) == 50 and dates[0].hour == 8
    assert all((b-a).total_seconds() > 900 for a,b in zip(dates, dates[1:]))


def test_midday_and_cooldown(plan):
    a,b,_ = plan
    now = dt.datetime(2026, 12, 25, 13, 20, tzinfo=ZoneInfo("Europe/Moscow"))
    record(a, now)
    assert not p.is_due(a, now + dt.timedelta(minutes=4))
    assert p.is_due(a, now + dt.timedelta(minutes=20))
    for acc, low in ((a,30),(b,8)):
        db.set_state("cap_from:"+acc["id"], "2026-12-25")
        assert p.hard_cap(acc, now.date()) == low
        assert p.hard_cap(acc, dt.date(2027,4,1)) == 50
        db.set_state("cooldown:"+acc["id"], time.time()+3600)
        assert not p.is_due(acc,now)
        assert p.run_once(acc["id"])["status"] == "cooldown"


def test_stock_by_profile(plan):
    a,b,_=plan
    with db.conn() as c:
        c.executemany("INSERT INTO photos(id,channel) VALUES(?,?)",
                      [(1,"alisseneuro"),(2,"alisseneuro"),(3,"soul_neuro"),(4,"other")])
        c.execute("INSERT INTO posts(account_id,status,photo_id) VALUES('alice_neuro','posted',1)")
        assert p.stock(c,a)==1 and p.stock(c,b)==1
