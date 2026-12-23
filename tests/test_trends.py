import subprocess
import time

import pytest

from pinbot import db, motion, telegram_bot as tg, trends as t, videos


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(db,"DATA",tmp_path)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN","offline")
    with db.conn() as c:
        t.setup(c)
        videos._seen(c)


def post(key, views="300", **kw):
    return {"post":key,"caption":"Пример видео","views":views,"duration":"0:12",**kw}


def test_parse_cdn_and_counters():
    assert [t.count(s) for s in ["1.2K","1,5М","1 222","0","—"]] == [1200,1500000,1222,0,None]
    assert t.duration("1:01:02")==3662
    assert not t.cdn("https://cdn4.telesco.pe.example.com/a")
    assert not t.cdn("https://cdn4.telesco.pe@localhost/a")
    x=videos.parse_videos("""<div class="tgme_widget_message" data-post="abcd/1">
        <time datetime="2026-01-03T08:05:01+00:00"></time>
        <i class="tgme_widget_message_video_thumb" style="background-image:url('https://cdn4.telesco.pe/x')"></i>
        <video src="blurred"></video><video class="js-message_video" src="clip"></video>
        <a class="tgme_widget_message_forwarded_from" href="https://t.me/original/5"></a></div>""")[0]
    assert x["src"]=="clip" and x["poster"].endswith("/x") and x["origin"]=="original/5"
    assert x["date"].startswith("2026-01-03")


def test_repeated_observations(store):
    now=int(time.time())
    with db.conn() as c:
        for i in range(5):
            t.ingest(c,"demo",post("demo/"+str(i),"100"),now)
        t.ingest(c,"demo",post("demo/77","200"),now)
        t.ingest(c,"demo",post("demo/77","400"),now+600)
    items=t.listing(now+600)
    peak=next(i for i in items if i["id"]=="demo/77")["sources"][0]
    assert len(items)==6 and peak["ratio"]==4 and peak["rate"]==1200
    assert all(r["sources"][0]["rate"] is None for r in t.listing(now+3000))
    with db.conn() as c:
        t.ingest(c,"demo",post("demo/77","—"),now+1200)
        assert c.execute("SELECT views FROM clips WHERE post='demo/77'").fetchone()[0]==400


def test_cross_channel(store):
    now=int(time.time())
    with db.conn() as c:
        t.ingest(c,"test",post("test/1",fingerprint="same"),now)
        t.ingest(c,"beta",post("beta/2",fingerprint="same"),now)
        t.ingest(c,"demo",post("demo/4",origin="beta/2"),now)
        t.ingest(c,"diff",post("diff/3"),now)
        t.ingest(c,"othr",post("othr/3"),now)
    t.change({"action":"saved","id":"test/1","value":True})
    t.change({"action":"used","id":"test/1","value":True})
    assert t.summary()["unique_clips"]==3
    with db.conn() as c:
        t.cleanup(c,now+31*t.DAY)
    [item]=t.listing()
    assert len(item["sources"])==3 and item["saved"] and item["used"]
    with pytest.raises(ValueError):
        t.change({"action":"published","id":"test/1","value":True})


def test_no_repeat_on_forward(store,monkeypatch):
    calls=[]
    videos.set_channels(["demo","test"])
    db.set_state("video_group",42)
    class Page:
        status_code=200
        def __init__(self,url):
            self.text=f'<div class="tgme_widget_message" data-post="{url.split("/")[-1]}/1"><video src="file"></video></div>'
    monkeypatch.setattr(videos.httpx.Client,"get",lambda self,url:Page(url))
    monkeypatch.setattr(t,"signatures",lambda http,v:{"fingerprint":"same"})
    monkeypatch.setattr(tg,"_call",lambda m,**kwargs:calls.append(m))
    monkeypatch.setattr(videos.time,"sleep",lambda s:None)
    assert videos.check(index_only=True)==0 and not calls
    assert videos.check()==1
    assert videos.check()==0
    assert calls==["sendVideo"] and len(t.listing())==1


def test_real_frame_matching(tmp_path):
    pytest.importorskip("imageio_ffmpeg")
    def make(source, crf):
        dest=tmp_path/"test.mp4"
        subprocess.run([motion.decoder(),"-y","-v","error","-f","lavfi","-i",
                        source+"=size=224x160:rate=20","-t","3","-c:v","libx264","-crf",str(crf),
                        "-threads","1","-pix_fmt","yuv420p","-movflags","+faststart",str(dest)],check=True)
        return motion.frames(dest.read_bytes())
    original=make("testsrc2",18)
    assert motion.matches(original,make("testsrc2",30))
    assert not motion.matches(original,make("smptebars",20))
    assert not motion.matches("","")


def test_alerts_opt_in(store,monkeypatch):
    sent=[]
    monkeypatch.setattr(tg,"send",lambda msg:sent.append(msg))
    monkeypatch.setattr(tg,"owner",lambda:"42")
    now=int(time.time())
    with db.conn() as c:
        for i in range(6):
            t.ingest(c,"demo",post("demo/"+str(i)),now-600)
        t.ingest(c,"demo",post("demo/1","2000"),now)
    t.alert()
    assert not sent
    t.change({"action":"alerts","value":True,"id":"owner"})
    t.alert()
    db.set_state("trend_last_alert",0)
    t.alert()
    assert len(sent)==1 and "demo/1" in sent[0]


def test_empty_feed_no_group(store):
    assert not t.payload()["items"]
    t.change({"action":"channel","id":"@sample","value":True})
    assert videos.channels()==["sample"]
    t.change({"action":"channel","id":"SAMPLE","value":False})
    assert not videos.channels()
