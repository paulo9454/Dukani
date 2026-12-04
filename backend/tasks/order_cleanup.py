from datetime import datetime, timedelta, timezone

from backend.db.mongo import get_db
from backend.services.inventory import restore_order_stock


def _parse_dt(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    except Exception:
        return None


def expire_stale_pending_orders(minutes: int = 30) -> int:
    """Expire abandoned orders and safely retry incomplete stock restoration."""
    db = get_db()
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    cutoff = now - timedelta(minutes=minutes)
    unlocked_filter = {
        "$or": [
            {"mpesa_stk_lock_until": {"$exists": False}},
            {"mpesa_stk_lock_until": None},
            {"mpesa_stk_lock_until": {"$lte": now_iso}},
        ]
    }
    expired = 0

    candidates = list(db.orders.find({
        "$or": [
            {
                "payment_status": "pending",
                "payment_method": "mpesa",
                "status": {"$in": ["pending", "created"]},
                "inventory_resolution": {"$exists": False},
            },
            {
                "payment_status": "expired",
                "inventory_resolution": "restored",
                "stock_restored": {"$ne": True},
            },
        ],
        "reservation_committed": {"$ne": True},
        "$and": [unlocked_filter],
    }, {
        "_id": 1,
        "created_at": 1,
        "last_stk_at": 1,
        "payment_status": 1,
        "payment_method": 1,
    }))

    for order in candidates:
        order_id = order["_id"]

        if order.get("payment_status") == "pending":
            activity_time = _parse_dt(
                order.get("last_stk_at") or order.get("created_at")
            )
            if not activity_time or activity_time > cutoff:
                continue

            claim = db.orders.update_one(
                {
                    "_id": order_id,
                    "payment_status": "pending",
                    "payment_method": "mpesa",
                    "status": {"$in": ["pending", "created"]},
                    "inventory_resolution": {"$exists": False},
                    "reservation_committed": {"$ne": True},
                    "$and": [unlocked_filter],
                },
                {"$set": {
                    "payment_status": "expired",
                    "status": "cancelled",
                    "inventory_resolution": "restored",
                    "expired_at": datetime.now(timezone.utc).isoformat(),
                    "expiry_reason": "pending_payment_timeout",
                }},
            )
            if not claim.matched_count:
                continue

        if restore_order_stock(order_id):
            expired += 1

    return expired
