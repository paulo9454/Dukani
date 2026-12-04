from datetime import datetime, timedelta, timezone

import mongomock
import pytest

from backend.tasks import order_cleanup
from backend.services import inventory


@pytest.fixture
def cleanup_db(monkeypatch):
    client = mongomock.MongoClient()
    db = client["dukani_cleanup_test"]

    monkeypatch.setattr(order_cleanup, "get_db", lambda: db)
    monkeypatch.setattr(inventory, "get_db", lambda: db)

    yield db
    client.close()


def add_old_order(db, **overrides):
    order = {
        "_id": "order-001",
        "shop_id": "shop-001",
        "payment_status": "pending",
        "payment_method": "mpesa",
        "status": "pending",
        "created_at": (
            datetime.now(timezone.utc) - timedelta(hours=2)
        ).isoformat(),
        "stock_reserved": True,
        "stock_restored": False,
        "reservation_committed": False,
        "items": [
            {"product_id": "product-001", "quantity": 2}
        ],
    }
    order.update(overrides)
    db.orders.insert_one(order)


def test_old_pending_order_expires_and_restores_stock(cleanup_db):
    db = cleanup_db
    db.products.insert_one({
        "_id": "product-001",
        "shop_id": "shop-001",
        "stock": 8,
        "reserved": 2,
    })
    add_old_order(db)

    assert order_cleanup.expire_stale_pending_orders() == 1

    order = db.orders.find_one({"_id": "order-001"})
    product = db.products.find_one({"_id": "product-001"})

    assert order["payment_status"] == "expired"
    assert order["status"] == "cancelled"
    assert order["inventory_resolution"] == "restored"
    assert order["stock_restored"] is True
    assert product["stock"] == 10
    assert product["reserved"] == 0


def test_recent_pending_order_is_not_expired(cleanup_db):
    db = cleanup_db
    add_old_order(
        db,
        created_at=datetime.now(timezone.utc).isoformat(),
    )

    assert order_cleanup.expire_stale_pending_orders() == 0

    order = db.orders.find_one({"_id": "order-001"})
    assert order["payment_status"] == "pending"
    assert order["status"] == "pending"


def test_incomplete_stock_restoration_is_retried(cleanup_db):
    db = cleanup_db
    add_old_order(db)

    # First attempt cannot restore stock because the product is missing.
    assert order_cleanup.expire_stale_pending_orders() == 0

    order = db.orders.find_one({"_id": "order-001"})
    assert order["payment_status"] == "expired"
    assert order["inventory_resolution"] == "restored"
    assert order.get("stock_restored") is False

    # Once the product exists, a later cleanup run completes restoration.
    db.products.insert_one({
        "_id": "product-001",
        "shop_id": "shop-001",
        "stock": 8,
        "reserved": 2,
    })

    assert order_cleanup.expire_stale_pending_orders() == 1

    product = db.products.find_one({"_id": "product-001"})
    order = db.orders.find_one({"_id": "order-001"})
    assert product["stock"] == 10
    assert product["reserved"] == 0
    assert order["stock_restored"] is True


def test_successfully_paid_order_is_not_expired(cleanup_db):
    db = cleanup_db
    add_old_order(
        db,
        payment_status="success",
        status="paid",
        inventory_resolution="committed",
        reservation_committed=True,
    )

    assert order_cleanup.expire_stale_pending_orders() == 0

    order = db.orders.find_one({"_id": "order-001"})
    assert order["payment_status"] == "success"
    assert order["status"] == "paid"
from datetime import datetime, timedelta, timezone


def test_active_mpesa_stk_lock_prevents_expiry(cleanup_db):
    db = cleanup_db
    add_old_order(
        db,
        mpesa_stk_lock_token="active-request",
        mpesa_stk_lock_until=(
            datetime.now(timezone.utc) + timedelta(minutes=1)
        ).isoformat(),
    )

    assert order_cleanup.expire_stale_pending_orders() == 0

    order = db.orders.find_one({"_id": "order-001"})
    assert order["payment_status"] == "pending"
    assert order["inventory_resolution"] is None if "inventory_resolution" in order else True


def test_recent_stk_request_prevents_old_order_expiry(cleanup_db):
    db = cleanup_db
    add_old_order(
        db,
        last_stk_at=datetime.now(timezone.utc).isoformat(),
    )

    assert order_cleanup.expire_stale_pending_orders() == 0

    order = db.orders.find_one({"_id": "order-001"})
    assert order["payment_status"] == "pending"
    assert order["status"] == "pending"


def test_cash_order_never_expires(cleanup_db):
    db = cleanup_db
    add_old_order(db, payment_method="cash")

    assert order_cleanup.expire_stale_pending_orders() == 0

    order = db.orders.find_one({"_id": "order-001"})
    assert order["payment_status"] == "pending"
    assert order["status"] == "pending"
    assert order["stock_restored"] is False


def test_legacy_order_without_payment_method_is_not_expired(cleanup_db):
    db = cleanup_db
    add_old_order(db, payment_method=None)

    # Simulate a legacy document where the field does not exist.
    db.orders.update_one(
        {"_id": "order-001"},
        {"$unset": {"payment_method": ""}},
    )

    assert order_cleanup.expire_stale_pending_orders() == 0

    order = db.orders.find_one({"_id": "order-001"})
    assert order["payment_status"] == "pending"
    assert order["status"] == "pending"
    assert order["stock_restored"] is False
