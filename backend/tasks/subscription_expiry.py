from datetime import datetime, timedelta, timezone


from pymongo.errors import DuplicateKeyError

from backend.db.mongo import get_db
from backend.services.subscription_service import parse_dt

KENYA_TZ = timezone(timedelta(hours=3), name="EAT")

REMINDER_STAGES = {
    7: ("SUBSCRIPTION_EXPIRY", "expires in 7 days"),
    3: ("SUBSCRIPTION_EXPIRY", "expires in 3 days"),
    1: ("SUBSCRIPTION_EXPIRY", "expires tomorrow"),
    0: ("SUBSCRIPTION_EXPIRED", "expires today"),
}


def run_subscription_expiry_reminders(today=None):
    """Create one in-app reminder per shop and expiry stage."""
    db = get_db()
    today = today or datetime.now(KENYA_TZ).date()

    # Sparse index leaves older notifications without a key unaffected.
    db.notifications.create_index(
        "notification_key",
        unique=True,
        sparse=True,
    )

    created = 0
    skipped = 0

    for shop in db.shops.find({}):
        shop_id = shop.get("_id")
        if not shop_id:
            continue

        sub = db.subscriptions.find_one({"shop_id": shop_id}) or {}

        plan = sub.get("plan") or shop.get("subscription_plan")
        status = sub.get("status") or shop.get("subscription_status")

        is_trial = plan == "trial" or status == "trial"

        if is_trial:
            expiry = parse_dt(
                sub.get("trial_end") or shop.get("trial_end_at")
            )
        else:
            expiry = parse_dt(
                sub.get("subscription_end")
                or sub.get("paid_until")
                or shop.get("subscription_end")
                or shop.get("paid_until")
            )

        if not expiry:
            continue

        expiry_date = expiry.astimezone(KENYA_TZ).date()
        days_remaining = (expiry_date - today).days

        if days_remaining not in REMINDER_STAGES:
            continue

        notification_type, description = REMINDER_STAGES[days_remaining]
        period = "free trial" if is_trial else "subscription"
        notification_key = (
            f"subscription-expiry:{shop_id}:{expiry_date.isoformat()}:{days_remaining}"
        )

        message = (
            f"Your {period} for {shop.get('name') or 'your shop'} "
            f"{description}. Please renew or upgrade to maintain access."
            if days_remaining > 0
            else (
                f"Your {period} for {shop.get('name') or 'your shop'} "
                "expires today. Please renew or upgrade to maintain access."
            )
        )

        try:
            result = db.notifications.update_one(
                {"notification_key": notification_key},
                {
                    "$setOnInsert": {
                        "_id": notification_key,
                        "notification_key": notification_key,
                        "owner_id": shop.get("owner_id"),
                        "shop_id": shop_id,
                        "type": notification_type,
                        "message": message,
                        "read": False,
                        "created_at": datetime.now(KENYA_TZ).isoformat(),
                        "subscription_end": expiry.isoformat(),
                        "reminder_days": days_remaining,
                    }
                },
                upsert=True,
            )
            if result.upserted_id is not None:
                created += 1
            else:
                skipped += 1
        except DuplicateKeyError:
            # Another worker may have created this reminder concurrently.
            skipped += 1

    return {"created": created, "skipped": skipped}


from celery import shared_task


@shared_task(name="backend.tasks.subscription_expiry.run_subscription_expiry_reminders_task")
def run_subscription_expiry_reminders_task():
    """Celery entry point for the daily subscription reminder run."""
    return run_subscription_expiry_reminders()

if __name__ == "__main__":
    result = run_subscription_expiry_reminders()
    print(
        "Subscription expiry reminders completed: "
        f"{result['created']} created, {result['skipped']} already existed."
    )
