from src.scheduler import build_scheduler


async def _noop():
    return None


def test_scheduler_registers_the_three_jobs():
    scheduler = build_scheduler(_noop, _noop, _noop)
    ids = {job.id for job in scheduler.get_jobs()}
    assert ids == {"collect_cycle", "daily_digest", "weekly_health"}


def test_scheduler_uses_madrid_time():
    scheduler = build_scheduler(_noop, _noop, _noop)
    assert "Madrid" in str(scheduler.timezone)


def test_cron_jobs_run_in_madrid_time():
    """A CronTrigger instance keeps its own timezone: the scheduler's setting
    does not reach it. Without an explicit one, the 8am digest fired at 8am
    UTC, which is 10am in Madrid."""
    scheduler = build_scheduler(_noop, _noop, _noop)

    for job_id in ("daily_digest", "weekly_health"):
        trigger = scheduler.get_job(job_id).trigger
        assert "Madrid" in str(trigger.timezone), f"{job_id} tourne en {trigger.timezone}"


def test_calibration_pass_is_scheduled_when_provided():
    scheduler = build_scheduler(_noop, _noop, _noop, _noop)
    assert scheduler.get_job("salary_calibration") is not None


def test_calibration_pass_is_optional():
    scheduler = build_scheduler(_noop, _noop, _noop)
    assert scheduler.get_job("salary_calibration") is None


def test_health_report_runs_weekly_not_daily():
    """Forty healthy sources do not deserve a message a day."""
    scheduler = build_scheduler(_noop, _noop, _noop)
    trigger = scheduler.get_job("weekly_health").trigger

    job_fields = {f.name: str(f) for f in trigger.fields}
    assert job_fields["day_of_week"] == "mon"
    assert job_fields["hour"] == "9"
    assert scheduler.get_job("daily_health") is None


def test_the_mail_sync_is_scheduled_when_provided():
    scheduler = build_scheduler(_noop, _noop, _noop, _noop, _noop)
    assert scheduler.get_job("mail_sync") is not None


def test_the_mail_sync_is_optional():
    """Without the three Gmail secrets, the task does not exist — exactly like
    calibration. The repository runs locally and in CI without a Google
    account."""
    scheduler = build_scheduler(_noop, _noop, _noop)
    assert scheduler.get_job("mail_sync") is None


def test_the_mail_sync_runs_hourly():
    scheduler = build_scheduler(_noop, _noop, _noop, _noop, _noop)
    trigger = scheduler.get_job("mail_sync").trigger
    assert trigger.interval.total_seconds() == 3600


def test_the_mail_sync_follows_the_configured_cadence():
    """`mail.sync_hours` drives the cadence, or it drives nothing: a documented
    setting that does not change the behaviour is a trap."""
    scheduler = build_scheduler(_noop, _noop, _noop, _noop, _noop,
                                mail_hours=3)
    trigger = scheduler.get_job("mail_sync").trigger
    assert trigger.interval.total_seconds() == 3 * 3600


def test_the_mail_sync_never_overlaps_itself():
    """`truncated` is a state held by the Gmail client: two cycles in parallel
    would read and write the same window."""
    assert build_scheduler(_noop, _noop, _noop, _noop, _noop) \
        .get_job("mail_sync").max_instances == 1
