from datetime import datetime, timedelta, timezone
import logging
import uuid

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from backend.db.mongo import get_db
from backend.services.email_service import send_subscription_expiry_email
from backend.services.subscription_service import parse_dt

logger = logging.getLogger(__name__)
KENYA_TZ = timezone(timedelta(hours=3), name="EAT")

REMINDER_STAGES = {
    7: ("SUBSCRIPTION_EXPIRY", "expires in 7 days"),
    3: ("SUBSCRIPTION_EXPIRY", "expires in 3 days"),
    1: ("SUBSCRIPTION_EXPIRY", "expires tomorrow"),
    0: ("SUBSCRIPTION_EXPIRED", "expires today"),
}
EMAIL_CLAIM_MINUTES = 15


def _send_reminder_email(db, notification, shop, period, expiry, days_remaining):
    """Claim email delivery atomically so multiple web workers cannot send duplicates."""
    owner_id = notification.get("owner_id")
    if not owner_id:
        return "skipped"

    owner = db.users.find_one({"_id": owner_id}, {"email": 1})
    email = (owner or {}).get("email")
    if not email:
        return "skipped"

    now = datetime.now(timezone.utc)
    claim_token = str(uuid.uuid4())
    stale_claim = (now - timedelta(minutes=EMAIL_CLAIM_MINUTES)).isoformat()
    claim = db.notifications.update_one(
        {
            "_id": notification["_id"],
            "email_sent": {"$ne": True},
            "$or": [
                {"email_claimed_at": {"$exists": False}},
                {"email_claimed_at": {"$lte": stale_claim}},
            ],
        },
        {"$set": {
            "email_claimed_at": now.isoformat(),
            "email_claim_token": claim_token,
        }},
    )
    if not claim.modified_count:
        return "skipped"

    result = send_subscription_expiry_email(
        email=email,
        shop_name=shop.get("name") or "your shop",
        period=period,
        expiry_date=expiry.astimezone(KENYA_TZ).strftime("%d %B %Y"),
        days_remaining=days_remaining,
    )
    if result.get("sent"):
        db.notifications.update_one(
            {"_id": notification["_id"], "email_claim_token": claim_token},
            {"$set": {
                "email_sent": True,
                "email_sent_at": datetime.now(timezone.utc).isoformat(),
            }, "$unset": {"email_claimed_at": "", "email_claim_token": ""}},
        )
        return "sent"

    # Missing Resend configuration is an intentional skip, not a delivery
    # failure. Do not keep reopening the daily scheduler for an unconfigured
    # integration; a real provider/network failure remains retryable.
    db.notifications.update_one(
        {"_id": notification["_id"], "email_claim_token": claim_token},
        {"$unset": {"email_claimed_at": "", "email_claim_token": ""}},
    )
    if result.get("reason") == "resend_not_configured":
        return "skipped"
    return "failed"


def run_subscription_expiry_reminders(today=None):
    """Create in-app reminders and send one email per shop and expiry stage."""
    db = get_db()
    today = today or datetime.now(KENYA_TZ).date()

    db.notifications.create_index(
        "notification_key",
        unique=True,
        sparse=True,
    )

    created = 0
    skipped = 0
    emails_sent = 0
    emails_failed = 0

    for shop in db.shops.find({}):
        shop_id = shop.get("_id")
        if not shop_id:
            continue

        sub = db.subscriptions.find_one({"shop_id": shop_id}) or {}
        plan = sub.get("plan") or shop.get("subscription_plan")
        status = sub.get("status") or shop.get("subscription_status")
        is_trial = plan == "trial" or status == "trial"

        if is_trial:
            expiry = parse_dt(sub.get("trial_end") or shop.get("trial_end_at"))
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
        )

        try:
            result = db.notifications.update_one(
                {"notification_key": notification_key},
                {"$setOnInsert": {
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
                }},
                upsert=True,
            )
            if result.upserted_id is not None:
                created += 1
            else:
                skipped += 1
        except DuplicateKeyError:
            skipped += 1

        notification = db.notifications.find_one({"notification_key": notification_key})
        if notification:
            email_status = _send_reminder_email(
                db, notification, shop, period, expiry, days_remaining
            )
            if email_status == "sent":
                emails_sent += 1
            elif email_status == "failed":
                emails_failed += 1

    return {
        "created": created,
        "skipped": skipped,
        "emails_sent": emails_sent,
        "emails_failed": emails_failed,
    }


def run_subscription_expiry_reminders_once_per_day():
    """Run reminders once per EAT calendar day across all web workers.

    A 30-minute lease lets another worker retry if the process dies mid-run.
    """
    db = get_db()
    today = datetime.now(KENYA_TZ).date()
    lock_id = f"subscription-reminders:{today.isoformat()}"
    now = datetime.now(timezone.utc)
    token = str(uuid.uuid4())
    stale_before = (now - timedelta(minutes=30)).isoformat()

    try:
        lock = db.task_locks.find_one_and_update(
            {
                "_id": lock_id,
                "completed": {"$ne": True},
                "$or": [
                    {"lease_until": {"$exists": False}},
                    {"lease_until": {"$lte": now.isoformat()}},
                ],
            },
            {"$set": {
                "token": token,
                "lease_until": (now + timedelta(minutes=30)).isoformat(),
                "started_at": now.isoformat(),
            }},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
    except DuplicateKeyError:
        # A different worker owns today's lease or has already completed it.
        return {"ran": False, "reason": "already_claimed"}

    if not lock or lock.get("token") != token:
        return {"ran": False, "reason": "already_claimed"}

    try:
        result = run_subscription_expiry_reminders(today=today)
        if result.get("emails_failed", 0):
            # Keep the daily task retryable; the next worker run can reclaim
            # after this short delay because failed email claims are released.
            db.task_locks.update_one(
                {"_id": lock_id, "token": token},
                {"$set": {
                    "lease_until": (
                        datetime.now(timezone.utc) + timedelta(minutes=10)
                    ).isoformat(),
                    "last_result": result,
                }},
            )
        else:
            db.task_locks.update_one(
                {"_id": lock_id, "token": token},
                {"$set": {
                    "completed": True,
                    "completed_at": datetime.now(timezone.utc).isoformat(),
                    "result": result,
                }, "$unset": {"lease_until": ""}},
            )
        return {"ran": True, **result}
    except Exception:
        db.task_locks.update_one(
            {"_id": lock_id, "token": token},
            {"$set": {"lease_until": stale_before}},
        )
        raise


from celery import shared_task


@shared_task(name="backend.tasks.subscription_expiry.run_subscription_expiry_reminders_task")
def run_subscription_expiry_reminders_task():
    """Celery entry point for the daily subscription reminder run."""
    return run_subscription_expiry_reminders()


if __name__ == "__main__":
    result = run_subscription_expiry_reminders()
    print(
        "Subscription expiry reminders completed: "
        f"{result['created']} created, {result['skipped']} already existed, "
        f"{result['emails_sent']} emails sent, {result['emails_failed']} failed."
    )
