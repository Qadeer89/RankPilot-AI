"""Celery application shared by the `rankpilot-worker` and `rankpilot-scheduler`
PM2 processes (SYSTEM_ARCHITECTURE.md #7). Run as:

    celery -A app.celery_app worker --concurrency 1
    celery -A app.celery_app beat
"""

from celery import Celery
from celery.schedules import crontab

from app.config import get_settings

settings = get_settings()

celery_app = Celery(
    "rankpilot",
    broker=settings.redis_url,
    backend=settings.redis_url,
    include=["app.tasks.example", "app.tasks.crawl", "app.tasks.scheduler"],
)

celery_app.conf.update(
    task_default_queue="rankpilot",
    task_track_started=True,
    # Concurrency 1 on the shared pilot VPS until load-tested
    # (SYSTEM_ARCHITECTURE.md #6).
    worker_concurrency=1,
)

celery_app.conf.beat_schedule = {
    "run-auto-publish": {
        "task": "app.tasks.scheduler.run_auto_publish",
        "schedule": crontab(minute="*/15"),
    },
    "sync-content-draft-pull-requests": {
        "task": "app.tasks.scheduler.sync_content_draft_pull_requests",
        "schedule": crontab(minute="*/10"),
    },
    "run-growth-cycle-for-all-websites": {
        "task": "app.tasks.scheduler.run_growth_cycle_for_all_websites",
        "schedule": crontab(hour=6, minute=20),
    },
    "daily-crawl-all-active-websites": {
        # Runs hourly now, not once daily -- the task itself decides
        # whether each website is actually due based on its own
        # crawl_frequency_hours (RankPilot AI Phase 8 "User Controls").
        "task": "app.tasks.scheduler.daily_crawl_all_active_websites",
        "schedule": crontab(minute=0),
    },
    "daily-sync-search-signals": {
        "task": "app.tasks.scheduler.daily_sync_search_signals_for_all_websites",
        "schedule": crontab(hour=1, minute=30),
    },
    "daily-usage-metering": {
        "task": "app.tasks.scheduler.record_daily_usage_for_all_websites",
        "schedule": crontab(hour=4, minute=0),
    },
    "weekly-reports-monday": {
        "task": "app.tasks.scheduler.generate_weekly_reports",
        "schedule": crontab(hour=5, minute=0, day_of_week=1),
    },
    "backlink-verification-weekly": {
        "task": "app.tasks.scheduler.verify_backlinks_for_all_websites",
        "schedule": crontab(hour=2, minute=15, day_of_week=3),
    },
    "history-maintenance-daily": {
        "task": "app.tasks.scheduler.run_history_maintenance",
        "schedule": crontab(hour=3, minute=30),
    },
    "retention-cleanup-daily": {
        "task": "app.tasks.scheduler.run_retention_cleanup",
        "schedule": crontab(hour=3, minute=0),
    },
    "daily-sync-performance-metrics": {
        "task": "app.tasks.scheduler.daily_sync_performance_metrics_for_all_websites",
        "schedule": crontab(hour=2, minute=30),
    },
    "daily-sync-url-inspection": {
        "task": "app.tasks.scheduler.daily_sync_url_inspection_for_all_websites",
        "schedule": crontab(hour=1, minute=45),
    },
    "poll-and-merge-github-prs": {
        # Short interval -- this is specifically for websites that
        # opted into auto-merge-on-CI-success, so a merge should land
        # soon after CI actually finishes, not hours later.
        "task": "app.tasks.scheduler.poll_and_merge_github_prs",
        "schedule": crontab(minute="*/10"),
    },
    "billing-maintenance": {
        # Expire finished subscriptions, remind about ending trials, retry events that were
        # waiting for another event, and reconcile with the payment provider.
        "task": "app.tasks.scheduler.run_billing_maintenance",
        "schedule": crontab(minute=15),
    },
}
