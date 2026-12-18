import io, os, sys, tempfile, time
os.environ["PINBOT_HOME"] = tempfile.mkdtemp()
import shutil, pathlib
root = pathlib.Path(__file__).resolve().parent.parent
shutil.copy(root / "config.example.yaml", os.environ["PINBOT_HOME"] + "/config.example.yaml")
from PIL import Image
from pinbot import db, pipeline, telegram_source, overlay
from pinbot.settings import DATA

HTML = '''<div class="tgme_widget_message" data-post="chan/12"><a class="tgme_widget_message_photo_wrap"
 style="width:800px;background-image:url('https://cdn.example/a.jpg')"></a>
 <div class="tgme_widget_message_text">Уютная гостиная в скандинавском стиле</div></div>'''

def test_parse():
    p = telegram_source.parse_channel_page(HTML)
    assert p == [{"post_id": "chan/12#0", "url": "https://cdn.example/a.jpg",
                  "caption": "Уютная гостиная в скандинавском стиле"}]

def test_dry_run_two_accounts_differ():
    buf = io.BytesIO(); Image.new("RGB", (1200, 900), (120, 150, 180)).save(buf, "JPEG")
    path = DATA / "x.jpg"; path.write_bytes(buf.getvalue())
    with db.conn() as c:
        for i in range(3):
            c.execute("INSERT INTO photos(channel,post_id,url,caption,path,fetched_at) VALUES(?,?,?,?,?,?)",
                      ("chan", f"chan/{i}", "u", "Уютная гостиная", str(path), time.time()))
        c.execute("UPDATE photos SET prompt='Снято на Canon G7X Mark III со вспышкой, вечерняя лайф-фотография на террасе'")
    r1 = pipeline.run_once("alice_neuro", force_dry=True); r2 = pipeline.run_once("alice_neuro", force_dry=True)
    assert r1["status"] == r2["status"] == "preview"
    assert r1["photo"] != r2["photo"]  # the same photo is never posted twice to one account
    img = Image.open(r1["preview_file"]); assert abs(img.width / img.height - 1000 / 1778) < 0.01 and img.height >= 900

def test_ramp_and_spread():
    import datetime as dt, zoneinfo
    acc = {"id": "a", "max_per_day": 100, "ramp": {"start": 20, "step": 15}, "window": ["08:00", "23:30"]}
    assert pipeline.daily_limit(acc) == 20
    tz = zoneinfo.ZoneInfo("Europe/Moscow")
    assert not pipeline.is_due(acc, dt.datetime(2026, 12, 18, 3, 0, tzinfo=tz))
    assert pipeline.is_due(acc, dt.datetime(2026, 12, 18, 9, 0, tzinfo=tz))
