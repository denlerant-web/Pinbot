import time
from unittest.mock import Mock

import pytest

from pinbot import db, miniapp, stats, telegram_bot as tg, video_stats as vs


@pytest.fixture
def local(tmp_path,monkeypatch):
    cfg={"accounts":[{"id":"alice_neuro","composio_account":"unit","board":"video"},
                     {"id":"adelneuro","composio_account":"other"}],"timezone":"UTC"}
    monkeypatch.setattr(db,"DATA",tmp_path)
    for mod in (stats,miniapp,tg):
        monkeypatch.setattr(mod,"load_config",lambda:cfg)
    monkeypatch.setattr(tg,"_mode",lambda:"ok")
    with db.conn() as c:
        c.execute("""CREATE TABLE video_pins(id INTEGER PRIMARY KEY,account_id TEXT,
                    file TEXT,pin_id TEXT,created_at REAL)""")
        c.execute("INSERT INTO posts(account_id,status,pin_id,created_at) VALUES('alice_neuro','posted','1',?)",(time.time(),))
        for pid,hours,name in (("2",25,"file_17.mp4"),("3",42,"test & <clip>"),("4",1,"new")):
            c.execute("INSERT INTO video_pins(account_id,pin_id,created_at,file) VALUES('alice_neuro',?,?,?)",
                      (pid,time.time()-3600*hours,name))
    metrics={"1":{"IMPRESSION":5000,"SAVE":100},
             "2":{"IMPRESSION":200,"SAVE":2,"PIN_CLICK":12,"OUTBOUND_CLICK":4,"VIDEO_MRC_VIEW":100,"VIDEO_P95":22},
             "3":{"IMPRESSION":0,"SAVE":0},"4":{}}
    def fetch(acc,tool,args):
        assert tool=="PINTEREST_LIST_PINS" and args["include_metrics"] and acc["id"]=="alice_neuro"
        ids=["2","3","4"] if args.get("bookmark") else ["1"]
        return {"items":[{"id":i,"pin_metrics":{"lifetime_metrics":metrics[i]}} for i in ids],
                "bookmark":None if args.get("bookmark") else "page2"}
    monkeypatch.setattr(stats.cp,"_run",fetch)
    return metrics


def test_photo_and_video_are_separate(local):
    assert stats.refresh()==3
    assert stats.report()["published_7d"]["impressions"]==5000
    assert stats.report()["last_fetch"]["alice_neuro"]==dict(received=1,published=1)
    report=vs.report()
    assert report["last_fetch"]["alice_neuro"]==dict(received=2,published=3)
    total=report["published_30d"]
    assert (total["pins"],total["measured"],total["impressions"],total["saves"])==(3,2,200,2)
    assert total["views"]==100 and total["p95"]==22 and total["ctr"]==2
    assert total["coverage"]["outbound"]==1 and total["clicks"]==12
    data=miniapp.snapshot()
    assert len(data["pins"])==1 and len(data["videoPins"])==3
    assert "test &amp; &lt;clip&gt;" in vs.text()
    assert "pinterest.com/pin/2/" in vs.text()
    assert "не публиковал" in vs.text(30,"adelneuro")
    assert report["top_by_clicks"][0]["url"].endswith("/2/")


def test_partial_real_zero_and_day_one_frozen(local):
    stats.refresh()
    local["2"]={"IMPRESSION":401,"OUTBOUND_CLICK":8}
    local["3"]={"PIN_CLICK":0}
    stats.refresh()
    rows={r["pin_id"]:r for r in vs.rows()}
    assert rows["3"]["impressions"]==0 and rows["3"]["saves"]==0
    assert rows["4"]["saves"] is None
    assert rows["2"]["impressions"]==401 and rows["2"]["saves"]==2
    assert rows["2"]["day1"]["impressions"]==200 and rows["2"]["day1"]["outbound"]==4
    assert rows["3"]["day1"] is None and rows["4"]["day1"] is None
    assert vs.report()["day1_samples"]==1


def test_rate_and_minimum_exposure(local):
    local["3"]={"IMPRESSION":99,"OUTBOUND_CLICK":60,"SAVE":50}
    local["4"]={"IMPRESSION":100,"OUTBOUND_CLICK":3,"SAVE":0}
    stats.refresh()
    assert [r["pin_id"] for r in vs.ranked(vs.rows(),"outbound")]==["4","2"]
    assert [r["pin_id"] for r in vs.ranked(vs.rows(),"saves")]==["2"]


def test_video_only_board_and_duplicate(local,monkeypatch):
    with db.conn() as c:
        c.execute("DELETE FROM posts")
        c.execute("INSERT INTO video_pins(account_id,pin_id,created_at) VALUES('alice_neuro','2',?)",(time.time(),))
    db.set_state("board_id:alice_neuro:video","111")
    monkeypatch.setattr(stats.cp,"board_id",Mock(side_effect=AssertionError))
    monkeypatch.setattr(stats.cp,"_run",lambda a,t,q:{"items":[{"id":"2","pin_metrics":{"IMPRESSION":12}}]}
                         if q.get("board_id")=="111" else {"items":[]})
    assert stats.refresh()==1 and len(vs.rows())==3
    assert vs.report()["published_30d"]["impressions"]==12
    assert stats.report()["published_7d"]["pins"]==0


def test_video_stats_menu(local,monkeypatch):
    stats.refresh()
    screen=Mock()
    monkeypatch.setattr(tg,"_screen",screen)
    monkeypatch.setenv("PUBLIC_BASE_URL","https://example.org")
    tg._video_report("7",40,7,"alice_neuro")
    assert "alice_neuro" in screen.call_args.args[2]
    assert "kind=video" in str(screen.call_args.args[3])
    assert "vstats:30:all" in str(tg._pin_rows())

