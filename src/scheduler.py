import logging

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

logger = logging.getLogger(__name__)

# A CronTrigger instance keeps ITS OWN timezone: the scheduler's setting does
# not apply to it. Without passing it explicitly, the 8 a.m. digest went out at
# 8 a.m. UTC, i.e. 10 a.m. in Madrid.
_TZ = "Europe/Madrid"


def build_scheduler(collect_fn, digest_fn, health_fn,
                    calibration_fn=None, mail_fn=None,
                    mail_hours: int = 1, backup_fn=None) -> AsyncIOScheduler:
    scheduler = AsyncIOScheduler(timezone=_TZ)

    scheduler.add_job(
        collect_fn,
        trigger=IntervalTrigger(hours=6),
        id="collect_cycle",
        name="Collection cycle",
        misfire_grace_time=1800,
        coalesce=True,
    )
    scheduler.add_job(
        digest_fn,
        trigger=CronTrigger(hour=8, minute=0, timezone=_TZ),
        id="daily_digest",
        name="Daily digest",
        misfire_grace_time=3600,
        coalesce=True,
    )
    # Weekly and not daily: forty sources that answer have nothing to announce
    # every morning, and a report one stops reading no longer signals failures.
    scheduler.add_job(
        health_fn,
        trigger=CronTrigger(day_of_week="mon", hour=9, minute=0, timezone=_TZ),
        id="weekly_health",
        name="Weekly source health report",
        misfire_grace_time=6 * 3600,
        coalesce=True,
    )
    if calibration_fn is not None:
        scheduler.add_job(
            calibration_fn,
            trigger=CronTrigger(hour=4, minute=30, timezone=_TZ),
            id="salary_calibration",
            name="Salary calibration pass",
            misfire_grace_time=3600,
            coalesce=True,
        )

    # At the pace of `mail.sync_hours`, and never registered without the Gmail
    # secrets: the bot must start without a Google account, locally as in CI.
    #
    # A generous `misfire_grace_time` and `coalesce`: after a restart, a single
    # catch-up is enough — the incremental window already carries everything
    # that was missed.
    #
    # `max_instances=1` is APScheduler's default, and it is written here
    # because it carries a property: the cycle reads `gmail.truncated`, a state
    # carried by the client, and two cycles in parallel would each move the
    # same window on their own.
    if mail_fn is not None:
        scheduler.add_job(
            mail_fn,
            trigger=IntervalTrigger(hours=mail_hours),
            id="mail_sync",
            name="Gmail follow-up sync",
            misfire_grace_time=1800,
            coalesce=True,
            max_instances=1,
        )

    # Daily, at night, away from the 6-hour cycles' heavy writes. The backup
    # API copies consistently while the bot writes anyway.
    if backup_fn is not None:
        scheduler.add_job(
            backup_fn,
            trigger=CronTrigger(hour=3, minute=30, timezone=_TZ),
            id="db_backup",
            name="Daily jobs.db snapshot",
            misfire_grace_time=6 * 3600,
            coalesce=True,
        )

    return scheduler
