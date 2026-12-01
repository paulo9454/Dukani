from datetime import datetime, timedelta, timezone

import mongomock
import pytest
from fastapi import HTTPException

from backend.services import subscription_service as service


@pytest.fixture
def subscription_db():
    client = mongomock.MongoClient()
    db = client["dukani_subscription_service_test"]
    yield db
    client.close()


@pytest.fixture
def fixed_now(monkeypatch):
    current = datetime(2026, 11, 27, 9, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(service, "now_utc", lambda: current)
    return current


def add_shop(db, shop, subscription=None):
    db.shops.insert_one(shop)
    if subscription is not None:
        db.subscriptions.insert_one(subscription)


def test_active_trial_has_pos_and_online_access(subscription_db, fixed_now):
    expiry = (fixed_now + timedelta(days=5)).isoformat()
    add_shop(
        subscription_db,
        {
            "_id": "trial-shop",
            "subscription_plan": "trial",
            "subscription_status": "trial",
            "trial_end_at": expiry,
        },
        {
            "shop_id": "trial-shop",
            "plan": "trial",
            "status": "trial",
            "trial_end": expiry,
        },
    )

    result = service.get_subscription(subscription_db, "trial-shop")

    assert result["active"] is True
    assert result["status"] == "trial"
    assert result["features"]["pos"] is True
    assert result["features"]["online"] is True


def test_expired_trial_has_no_access(subscription_db, fixed_now):
    expiry = (fixed_now - timedelta(seconds=1)).isoformat()
    add_shop(
        subscription_db,
        {
            "_id": "expired-trial",
            "subscription_plan": "trial",
            "subscription_status": "trial",
            "trial_end_at": expiry,
        },
    )

    result = service.get_subscription(subscription_db, "expired-trial")

    assert result["active"] is False
    assert result["status"] == "expired"
    assert result["features"]["pos"] is False
    assert result["features"]["online"] is False


def test_active_paid_subscription_has_pos_access(subscription_db, fixed_now):
    expiry = (fixed_now + timedelta(days=10)).isoformat()
    add_shop(
        subscription_db,
        {
            "_id": "paid-pos",
            "subscription_plan": "pos",
            "subscription_status": "active",
            "subscription_end": expiry,
        },
        {
            "shop_id": "paid-pos",
            "plan": "pos",
            "status": "active",
            "is_paid": True,
            "subscription_end": expiry,
        },
    )

    result = service.get_subscription(subscription_db, "paid-pos")

    assert result["active"] is True
    assert result["features"]["pos"] is True
    assert result["features"]["online"] is False


def test_expired_paid_subscription_has_no_access(subscription_db, fixed_now):
    expiry = (fixed_now - timedelta(seconds=1)).isoformat()
    add_shop(
        subscription_db,
        {
            "_id": "expired-paid",
            "subscription_plan": "pos_online",
            "subscription_status": "active",
            "subscription_end": expiry,
        },
        {
            "shop_id": "expired-paid",
            "plan": "pos_online",
            "status": "active",
            "is_paid": True,
            "subscription_end": expiry,
        },
    )

    result = service.get_subscription(subscription_db, "expired-paid")

    assert result["active"] is False
    assert result["status"] == "expired"
    assert result["features"]["pos"] is False
    assert result["features"]["online"] is False


@pytest.mark.parametrize("expiry", [None, "not-a-date"])
def test_paid_subscription_without_valid_expiry_has_no_access(
    subscription_db, fixed_now, expiry
):
    shop = {
        "_id": "undated-paid",
        "subscription_plan": "pos_online",
        "subscription_status": "active",
    }
    subscription = {
        "shop_id": "undated-paid",
        "plan": "pos_online",
        "status": "active",
        "is_paid": True,
    }

    if expiry is not None:
        shop["subscription_end"] = expiry
        subscription["subscription_end"] = expiry

    add_shop(subscription_db, shop, subscription)

    result = service.get_subscription(subscription_db, "undated-paid")

    assert result["active"] is False
    assert result["status"] == "expired"
    assert result["features"]["pos"] is False
    assert result["features"]["online"] is False


def test_pos_only_plan_cannot_use_online(subscription_db, fixed_now):
    expiry = (fixed_now + timedelta(days=10)).isoformat()
    add_shop(
        subscription_db,
        {
            "_id": "pos-only",
            "subscription_plan": "pos",
            "subscription_status": "active",
            "subscription_end": expiry,
        },
    )

    with pytest.raises(HTTPException) as exc:
        service.require_online(subscription_db, "pos-only")

    assert exc.value.status_code == 403


def test_days_left_uses_kenya_calendar_date(subscription_db, monkeypatch):
    now = datetime(2026, 11, 27, 21, 30, tzinfo=timezone.utc)
    expiry = datetime(2026, 11, 28, 0, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(service, "now_utc", lambda: now)

    add_shop(
        subscription_db,
        {
            "_id": "midnight-paid",
            "subscription_plan": "pos",
            "subscription_status": "active",
            "subscription_end": expiry.isoformat(),
        },
        {
            "shop_id": "midnight-paid",
            "plan": "pos",
            "status": "active",
            "is_paid": True,
            "subscription_end": expiry.isoformat(),
        },
    )

    result = service.get_subscription(subscription_db, "midnight-paid")

    assert result["active"] is True
    assert result["days_left"] == 0

