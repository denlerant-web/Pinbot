"""Posting schedule: per-account times with random jitter, plus collecting photos every 2 hours."""
import datetime
import logging

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from . import db
from .pipeline import collect_all, run_once
from .settings import load_config

log = logging.getLogger("pinbot")


def _job(account_id: str) -> None:
    res = run_once(account_id)
    log.info("post %s", res)
    from . import telegram_bot as tg
    if res.get("cooldown"):
        tg.notify(f"🛑 {account_id}: Pinterest включил антиспам-блок. Аккаунт отдыхает 24 часа, потом продолжит "
                  f"с пониженным лимитом.", key=f"cooldown:{account_id}", every_s=12 * 3600)
    elif res.get("status") == "error":
        tg.notify(f"❌ {account_id}: пин не опубликован.\n{res.get('error', '')[:600]}",
                  key=f"err:{account_id}:{res.get('error', '')[:40]}")
    elif res.get("status") == "no_new_photos":
        tg.notify(f"📭 {account_id}: новые фото в канале закончились, жду новых постов.",
                  key=f"nophotos:{account_id}", every_s=12 * 3600)


def _collect() -> None:
    try:
        log.info("collected %s new photos", collect_all())
    except Exception:
        log.exception("collect failed")


def _repin(acc: dict, cfg: dict, now) -> None:
    from . import repins
    per_day = acc.get("repins_per_day", (cfg.get("repins") or {}).get("per_day", 0))
    import time as _time
    if float(db.get_state(f"cooldown:{acc['id']}") or 0) > _time.time():
        return
    if not acc.get("window") or db.get_state("paused") == "1" or not repins.is_due(acc, per_day, now):
        return
    try:
        res = repins.save_one(acc, cfg)
    except Exception as e:
        res = {"status": "error", "error": str(e)[:300]}
    log.info("repin %s", res)
    if res.get("status") == "error":
        from . import telegram_bot as tg
        tg.notify(f"⚠️ {acc['id']}: не получилось сохранить чужой пин.\n{res.get('error', '')[:400]}",
                  key=f"repin:{acc['id']}", every_s=6 * 3600)


def _collect_repins() -> None:
    from . import repins
    try:
        log.info("repin pool +%s", repins.collect(load_config()))
    except Exception:
        log.exception("repin collect failed")


def build() -> BackgroundScheduler:
    cfg = load_config()
    tz = cfg.get("timezone", "UTC")
    s = BackgroundScheduler(timezone=tz)
    from . import crm, support, voice, radar
    s.add_job(radar.scan, IntervalTrigger(minutes=15), id="competitor_updates", max_instances=1,
              coalesce=True, next_run_time=datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(seconds=15))
    s.add_job(voice.tick, IntervalTrigger(seconds=15), id="personal_reminders", max_instances=1,
              coalesce=True, misfire_grace_time=30)
    s.add_job(support.purge, IntervalTrigger(minutes=1), id="support_expiry", max_instances=1,
              coalesce=True, next_run_time=datetime.datetime.now(datetime.timezone.utc))
    s.add_job(crm.tick, IntervalTrigger(minutes=1), id="crm_reminders", max_instances=1,
              coalesce=True, misfire_grace_time=60)
    s.add_job(_collect, IntervalTrigger(hours=2), id="collect", next_run_time=datetime.datetime.now(datetime.timezone.utc))
    def _tick() -> None:
        import zoneinfo
        from .pipeline import is_due
        now = datetime.datetime.now(zoneinfo.ZoneInfo(tz))
        cfg_now = load_config()
        for acc in cfg_now["accounts"]:
            if acc.get("window") and is_due(acc, now):
                _job(acc["id"])
            _repin(acc, cfg_now, now)

    def _stats() -> None:
        try:
            from . import stats
            log.info("stats refreshed for %s pins", stats.refresh())
            db.set_state("stats_error", "")
        except Exception as e:
            log.exception("stats refresh failed")
            db.set_state("stats_error", str(e)[:300])
            from . import telegram_bot as tg
            tg.notify(f"⚠️ Не удалось обновить статистику Pinterest: {str(e)[:300]}", key="stats_error", every_s=6 * 3600)

    s.add_job(_stats, IntervalTrigger(hours=1), id="stats",
              next_run_time=datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=3))
    def _daily_report() -> None:
        from . import telegram_bot as tg
        tg.send("<b>Итоги дня</b>\n\n" + tg.stats_text(), parse_mode="HTML")

    def _videos() -> None:
        from . import videos
        try:
            n = videos.check()
            if n:
                log.info("videos sent: %s", n)
        except Exception:
            log.exception("videos check failed")

    def _warm_feed():
        from . import videos
        if not db.get_state("trend_updated"):
            videos.check(index_only=True)

    s.add_job(_warm_feed, "date", run_date=datetime.datetime.now(datetime.timezone.utc)
              + datetime.timedelta(seconds=12), id="warm_feed")

    def _video_queue() -> None:
        from . import video_pins
        try:
            video_pins.run_queue(load_config())
            db.set_state("video_queue_error", "")
        except Exception as e:
            log.exception("video queue failed")
            db.set_state("video_queue_error", f"{type(e).__name__}: {str(e)[:250]}")

    from . import shorts_queue, shorts_diagnostics
    s.add_job(shorts_diagnostics.check, "date", id="youtube_diagnostics",
              run_date=datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(seconds=8),
              misfire_grace_time=120)
    s.add_job(shorts_queue.tick, IntervalTrigger(seconds=30), id="youtube_shorts",
              max_instances=1, coalesce=True, misfire_grace_time=60)
    s.add_job(_video_queue, IntervalTrigger(minutes=2), id="video_queue", max_instances=1, coalesce=True)
    s.add_job(_videos, IntervalTrigger(minutes=10, jitter=60), id="videos", max_instances=1, coalesce=True)
    s.add_job(_collect_repins, IntervalTrigger(hours=6), id="repin_pool",
              next_run_time=datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=1))
    s.add_job(_daily_report, CronTrigger(hour=23, minute=59, timezone=tz), id="daily_report")
    s.add_job(_tick, IntervalTrigger(minutes=3, jitter=30), id="tick", max_instances=1, coalesce=True)
    for acc in cfg["accounts"]:
        for i, hhmm in enumerate(acc.get("schedule", [])):
            h, m = map(int, hhmm.split(":"))
            s.add_job(_job, CronTrigger(hour=h, minute=m, timezone=tz, jitter=acc.get("jitter_minutes", 15) * 60),
                      args=[acc["id"]], id=f'{acc["id"]}-{i}', misfire_grace_time=3600, coalesce=True)
    return s
