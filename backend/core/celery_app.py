from celery import Celery
from celery.schedules import crontab
from backend.core.settings import settings

celery = Celery(
    "dukani",
    broker=settings.redis_url,
    backend=settings.redis_url,
)

celery.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="Africa/Nairobi",
    enable_utc=False,
)

# 🔥 IMPORT TASKS
import backend.tasks.reports
import backend.tasks.subscription_expiry

# =========================
# ⏰ DAILY REPORT (7AM)
# =========================
celery.conf.beat_schedule = {
    "daily-report": {
        "task": "backend.tasks.reports.send_daily_reports_task",
        "schedule": crontab(hour=7, minute=0),
    },
    "subscription-expiry-reminders": {
        "task": "backend.tasks.subscription_expiry.run_subscription_expiry_reminders_task",
        "schedule": crontab(hour=7, minute=5),
    }
}
