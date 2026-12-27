"""Prepare in-app prompts for owners to review 14-day creditor statements."""
from datetime import datetime, timedelta, timezone
import logging
from pymongo.errors import DuplicateKeyError
from backend.db.mongo import get_db

logger = logging.getLogger(__name__)
INTERVAL_DAYS = 14


def run_credit_statement_reminders(today=None):
    db = get_db()
    today = today or datetime.now(timezone.utc).date()
    created = 0
    skipped = 0
    db.notifications.create_index("notification_key", unique=True, sparse=True)

    for shop in db.shops.find({"credit_reminders_enabled": True}):
        shop_id = shop.get("_id")
        if not shop_id:
            continue
        for credit in db.credit_customers.find({"shop_id": shop_id, "balance": {"$gt": 0}}):
            credit_id = credit.get("_id")
            if not credit_id:
                continue
            last = db.credit_statement_history.find_one(
                {"credit_id": credit_id, "shop_id": shop_id},
                sort=[("created_at", -1)],
            )
            if last:
                try:
                    last_date = datetime.fromisoformat(last["created_at"].replace("Z", "+00:00")).date()
                except (ValueError, TypeError, KeyError):
                    last_date = today
                if (today - last_date).days < INTERVAL_DAYS:
                    continue
            prior_notice = db.notifications.find_one(
                {"shop_id": shop_id, "credit_id": credit_id, "type": "CREDIT_STATEMENT_DUE"},
                sort=[("created_at", -1)],
            )
            if prior_notice:
                try:
                    notice_date = datetime.fromisoformat(prior_notice["created_at"].replace("Z", "+00:00")).date()
                except (ValueError, TypeError, KeyError):
                    notice_date = today
                if (today - notice_date).days < INTERVAL_DAYS:
                    continue
            key = f"credit-statement:{shop_id}:{credit_id}:{today.isoformat()}"
            message = (
                f"Prepare a credit statement for {credit.get('customer_name') or credit.get('name') or 'a customer'} "
                f"({shop.get('name') or 'your shop'}). Outstanding balance: KES {float(credit.get('balance') or 0):,.2f}. "
                "Review and share it through WhatsApp if appropriate."
            )
            try:
                result = db.notifications.update_one(
                    {"notification_key": key},
                    {"$setOnInsert": {
                        "_id": key, "notification_key": key, "owner_id": shop.get("owner_id"),
                        "shop_id": shop_id, "type": "CREDIT_STATEMENT_DUE", "credit_id": credit_id,
                        "message": message, "read": False,
                        "created_at": datetime.now(timezone.utc).isoformat(),
                    }},
                    upsert=True,
                )
                if result.upserted_id is not None:
                    created += 1
                else:
                    skipped += 1
            except DuplicateKeyError:
                skipped += 1
    return {"created": created, "skipped": skipped}
