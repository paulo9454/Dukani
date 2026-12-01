import importlib
from datetime import datetime, timedelta, timezone

import mongomock
import pytest

payments_router = importlib.import_module("backend.routers.payments")


@pytest.fixture
def payment_db(monkeypatch):
    client = mongomock.MongoClient()
    db = client["dukani_subscription_test"]

    monkeypatch.setattr(payments_router, "get_db", lambda: db)

    yield db
    client.close()


def add_successful_payment(db, reference="renewal-001", plan="pos"):
    payment = {
        "reference": reference,
        "shop_id": "shop-001",
        "subscription_plan": plan,
        "payment_type": "subscription",
        "status": "success",
    }
    db.payments.insert_one(payment)
    return payment


def test_renewal_preserves_remaining_paid_days(payment_db):
    now = datetime.now(timezone.utc)
    current_expiry = now + timedelta(days=12)
    original_start = (now - timedelta(days=18)).isoformat()

    payment_db.shops.insert_one({
        "_id": "shop-001",
        "subscription_plan": "pos",
        "subscription_status": "active",
        "subscription_start": original_start,
        "subscription_end": current_expiry.isoformat(),
    })

    payment_db.subscriptions.insert_one({
        "shop_id": "shop-001",
        "plan": "pos",
        "status": "active",
        "is_paid": True,
        "subscription_start": original_start,
        "subscription_end": current_expiry.isoformat(),
    })

    payment = add_successful_payment(payment_db)

    assert payments_router._activate_subscription(payment) is True

    shop = payment_db.shops.find_one({"_id": "shop-001"})
    sub = payment_db.subscriptions.find_one({"shop_id": "shop-001"})

    new_expiry = datetime.fromisoformat(sub["subscription_end"])

    assert new_expiry == current_expiry + timedelta(days=30)
    assert shop["subscription_end"] == sub["subscription_end"]
    assert shop["subscription_start"] == original_start
    assert sub["subscription_start"] == original_start
    assert payment_db.payments.find_one(
        {"reference": "renewal-001"}
    )["subscription_activated_at"]


def test_expired_subscription_starts_new_30_day_period(payment_db):
    now = datetime.now(timezone.utc)
    old_expiry = now - timedelta(days=3)

    payment_db.shops.insert_one({
        "_id": "shop-001",
        "subscription_plan": "pos",
        "subscription_status": "expired",
        "subscription_start": (now - timedelta(days=33)).isoformat(),
        "subscription_end": old_expiry.isoformat(),
    })

    payment = add_successful_payment(payment_db, "renewal-002")

    before_activation = datetime.now(timezone.utc)
    assert payments_router._activate_subscription(payment) is True
    after_activation = datetime.now(timezone.utc)

    shop = payment_db.shops.find_one({"_id": "shop-001"})
    new_expiry = datetime.fromisoformat(shop["subscription_end"])
    new_start = datetime.fromisoformat(shop["subscription_start"])

    assert before_activation <= new_start <= after_activation
    assert before_activation + timedelta(days=30) <= new_expiry
    assert new_expiry <= after_activation + timedelta(days=30)


def test_failed_payment_does_not_activate_subscription(payment_db):
    payment_db.shops.insert_one({
        "_id": "shop-001",
        "subscription_plan": "pos",
        "subscription_status": "expired",
    })

    payment = add_successful_payment(payment_db, "renewal-003")
    payment["status"] = "failed"

    assert payments_router._activate_subscription(payment) is False

    shop = payment_db.shops.find_one({"_id": "shop-001"})
    assert shop["subscription_status"] == "expired"
    assert shop.get("subscription_end") is None


def test_already_activated_payment_does_not_extend_again(payment_db):
    now = datetime.now(timezone.utc)
    current_expiry = now + timedelta(days=12)

    payment_db.shops.insert_one({
        "_id": "shop-001",
        "subscription_plan": "pos",
        "subscription_status": "active",
        "subscription_end": current_expiry.isoformat(),
    })

    payment = add_successful_payment(payment_db, "renewal-004")
    payment["subscription_activated_at"] = now.isoformat()

    assert payments_router._activate_subscription(payment) is False

    shop = payment_db.shops.find_one({"_id": "shop-001"})
    assert shop["subscription_end"] == current_expiry.isoformat()
