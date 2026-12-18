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
    log.info("post %s", run_once(account_id))


def _collect() -> None:
    try:
        log.info("collected %s new photos", collect_all())
    except Exception:
        log.exception("collect failed")


def build() -> BackgroundScheduler:
    cfg = load_config()
    tz = cfg.get("timezone", "UTC")
    s = BackgroundScheduler(timezone=tz)
    s.add_job(_collect, IntervalTrigger(hours=2), id="collect", next_run_time=datetime.datetime.now(datetime.timezone.utc))
    def _tick() -> None:
        import zoneinfo
        from .pipeline import is_due
        now = datetime.datetime.now(zoneinfo.ZoneInfo(tz))
        for acc in load_config()["accounts"]:
            if acc.get("window") and is_due(acc, now):
                _job(acc["id"])

    def _stats() -> None:
        try:
            from . import stats
            log.info("stats refreshed for %s pins", stats.refresh())
            db.set_state("stats_error", "")
        except Exception as e:
            log.exception("stats refresh failed")
            db.set_state("stats_error", str(e)[:300])

    s.add_job(_stats, IntervalTrigger(hours=1), id="stats",
              next_run_time=datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=3))
    s.add_job(_tick, IntervalTrigger(minutes=3, jitter=30), id="tick", max_instances=1, coalesce=True)
    for acc in cfg["accounts"]:
        for i, hhmm in enumerate(acc.get("schedule", [])):
            h, m = map(int, hhmm.split(":"))
            s.add_job(_job, CronTrigger(hour=h, minute=m, timezone=tz, jitter=acc.get("jitter_minutes", 15) * 60),
                      args=[acc["id"]], id=f'{acc["id"]}-{i}', misfire_grace_time=3600, coalesce=True)
    return s
