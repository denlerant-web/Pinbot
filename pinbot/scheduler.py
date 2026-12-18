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
    if res.get("status") == "error":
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
            from . import telegram_bot as tg
            tg.notify(f"⚠️ Не удалось обновить статистику Pinterest: {str(e)[:300]}", key="stats_error", every_s=6 * 3600)

    s.add_job(_stats, IntervalTrigger(hours=1), id="stats",
              next_run_time=datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=3))
    def _daily_report() -> None:
        from . import telegram_bot as tg
        tg.send("🌙 Итоги дня\n\n" + tg.stats_text())

    s.add_job(_daily_report, CronTrigger(hour=23, minute=59, timezone=tz), id="daily_report")
    s.add_job(_tick, IntervalTrigger(minutes=3, jitter=30), id="tick", max_instances=1, coalesce=True)
    for acc in cfg["accounts"]:
        for i, hhmm in enumerate(acc.get("schedule", [])):
            h, m = map(int, hhmm.split(":"))
            s.add_job(_job, CronTrigger(hour=h, minute=m, timezone=tz, jitter=acc.get("jitter_minutes", 15) * 60),
                      args=[acc["id"]], id=f'{acc["id"]}-{i}', misfire_grace_time=3600, coalesce=True)
    return s
