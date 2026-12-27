from datetime import datetime, timedelta, timezone
import importlib

import mongomock
import pytest
from fastapi import HTTPException


payments = importlib.import_module("backend.routers.payments")


@pytest.fixture
def stk_db(monkeypatch):
    client = mongomock.MongoClient()
    db = client["dukani_mpesa_stk_test"]
    calls = []

    monkeypatch.setattr(payments, "get_db", lambda: db)
    monkeypatch.setattr(payments, "_already_paid", lambda order_id: False)
    monkeypatch.setattr(payments, "_mpesa_cfg", lambda shop: {"shortcode": "12345"})
    monkeypatch.setattr(payments, "_mpesa_cfg_complete", lambda cfg: True)

    def fake_stk(cfg, order_id, amount, phone):
        calls.append((order_id, amount, phone))
        return "TEST-STK-REFERENCE", {
            "ResponseCode": "0",
            "CheckoutRequestID": "TEST-STK-REFERENCE",
        }

    monkeypatch.setattr(payments, "_stk_push", fake_stk)

    yield db, calls
    client.close()


def add_pending_order(db, **overrides):
    order = {
        "_id": "order-stk-001",
        "shop_id": "shop-001",
        "total": 500.0,
        "payment_status": "pending",
        "status": "pending",
        "customer_info": {"phone": "254712345678"},
        "created_at": (
            datetime.now(timezone.utc) - timedelta(hours=2)
        ).isoformat(),
        "last_stk_at": (
            datetime.now(timezone.utc) - timedelta(minutes=2)
        ).isoformat(),
        "mpesa_retry_count": 0,
        "stock_restored": False,
        "reservation_committed": False,
        "items": [],
    }
    order.update(overrides)
    db.orders.insert_one(order)


def test_initial_stk_succeeds_for_pending_order(stk_db):
    db, calls = stk_db
    add_pending_order(db)

    response = payments.mpesa_stk_push(
        {"order_id": "order-stk-001", "phone": "254712345678"},
        user=None,
    )

    assert response["status"] == "initiated"
    assert len(calls) == 1
    assert calls[0][1] == 500.0
    assert db.payments.count_documents({"order_id": "order-stk-001"}) == 1

    order = db.orders.find_one({"_id": "order-stk-001"})
    assert order["payment_status"] == "pending"
    assert order["last_stk_at"]
    assert "mpesa_stk_lock_token" not in order
    assert "mpesa_stk_lock_until" not in order


def test_initial_stk_rejects_expired_order(stk_db):
    db, calls = stk_db
    add_pending_order(
        db,
        payment_status="expired",
        status="cancelled",
        inventory_resolution="restored",
        stock_restored=True,
    )

    with pytest.raises(HTTPException) as exc:
        payments.mpesa_stk_push(
            {"order_id": "order-stk-001", "phone": "254712345678"},
            user=None,
        )

    assert exc.value.status_code == 409
    assert calls == []
    assert db.payments.count_documents({}) == 0


def test_retry_succeeds_without_reopening_order(stk_db):
    db, calls = stk_db
    add_pending_order(db)

    response = payments.mpesa_retry(
        {"order_id": "order-stk-001", "phone": "254712345678"},
        user=None,
    )

    assert response["success"] is True
    assert response["retries_left"] == payments.MPESA_MAX_RETRIES - 1
    assert len(calls) == 1
    assert calls[0][1] == 500.0

    order = db.orders.find_one({"_id": "order-stk-001"})
    assert order["payment_status"] == "pending"
    assert order["mpesa_retry_count"] == 1
    assert "mpesa_stk_lock_token" not in order
    assert "mpesa_stk_lock_until" not in order


def test_retry_rejects_expired_order(stk_db):
    db, calls = stk_db
    add_pending_order(
        db,
        payment_status="expired",
        status="cancelled",
        inventory_resolution="restored",
        stock_restored=True,
    )

    with pytest.raises(HTTPException) as exc:
        payments.mpesa_retry(
            {"order_id": "order-stk-001", "phone": "254712345678"},
            user=None,
        )

    assert exc.value.status_code == 409
    assert calls == []
    assert db.payments.count_documents({}) == 0


def test_retry_limit_is_enforced(stk_db):
    db, calls = stk_db
    add_pending_order(db, mpesa_retry_count=payments.MPESA_MAX_RETRIES)

    with pytest.raises(HTTPException) as exc:
        payments.mpesa_retry(
            {"order_id": "order-stk-001", "phone": "254712345678"},
            user=None,
        )

    assert exc.value.status_code == 429
    assert calls == []


def test_concurrent_retry_claim_cannot_increment_twice(stk_db):
    db, _ = stk_db
    add_pending_order(db)

    first = payments._claim_mpesa_stk_order(
        db, "order-stk-001", retry=True
    )
    second = payments._claim_mpesa_stk_order(
        db, "order-stk-001", retry=True
    )

    assert first is not None
    assert second is None

    order = db.orders.find_one({"_id": "order-stk-001"})
    assert order["mpesa_retry_count"] == 1

def test_initial_stk_rejects_unconfirmed_daraja_response(stk_db, monkeypatch):
    db, _ = stk_db
    add_pending_order(db)

    monkeypatch.setattr(
        payments,
        "_stk_push",
        lambda cfg, order_id, amount, phone: ("PLACEHOLDER-REFERENCE", None),
    )

    with pytest.raises(HTTPException) as exc:
        payments.mpesa_stk_push(
            {"order_id": "order-stk-001", "phone": "254712345678"},
            user=None,
        )

    assert exc.value.status_code == 502
    assert db.payments.count_documents({"order_id": "order-stk-001"}) == 0

    order = db.orders.find_one({"_id": "order-stk-001"})
    assert order["payment_status"] == "pending"
    assert order["stock_restored"] is False
    assert order["reservation_committed"] is False
    assert "mpesa_stk_lock_token" not in order
    assert "mpesa_stk_lock_until" not in order


def test_retry_rejects_unconfirmed_daraja_response(stk_db, monkeypatch):
    db, _ = stk_db
    add_pending_order(db)

    monkeypatch.setattr(
        payments,
        "_stk_push",
        lambda cfg, order_id, amount, phone: ("PLACEHOLDER-REFERENCE", None),
    )

    with pytest.raises(HTTPException) as exc:
        payments.mpesa_retry(
            {"order_id": "order-stk-001", "phone": "254712345678"},
            user=None,
        )

    assert exc.value.status_code == 502
    assert db.payments.count_documents({"order_id": "order-stk-001"}) == 0

    order = db.orders.find_one({"_id": "order-stk-001"})
    assert order["payment_status"] == "pending"
    assert order["stock_restored"] is False
    assert order["reservation_committed"] is False
    assert order["mpesa_retry_count"] == 1
    assert "mpesa_stk_lock_token" not in order
    assert "mpesa_stk_lock_until" not in order



def test_initial_stk_uses_backend_calculated_mpesa_due(stk_db):
    db, calls = stk_db
    add_pending_order(db, mpesa_due=125.0)

    response = payments.mpesa_stk_push(
        {"order_id": "order-stk-001", "phone": "254712345678"},
        user=None,
    )

    payment = db.payments.find_one({"order_id": "order-stk-001"})

    assert response["status"] == "initiated"
    assert calls[0][1] == 125.0
    assert payment["amount"] == 125.0


def test_retry_uses_same_backend_calculated_mpesa_due(stk_db):
    db, calls = stk_db
    add_pending_order(db, mpesa_due=75.0)

    response = payments.mpesa_retry(
        {"order_id": "order-stk-001", "phone": "254712345678"},
        user=None,
    )

    payment = db.payments.find_one({"order_id": "order-stk-001"})

    assert response["success"] is True
    assert calls[0][1] == 75.0
    assert payment["amount"] == 75.0

def add_walkin_mill_card_order(db):
    add_pending_order(
        db,
        customer_info={},
        mill_card_redemption={
            "mpesa_phone": "254712345678",
            "shortfall_method": "mpesa",
            "shortfall": 125.0,
        },
        mpesa_due=125.0,
    )


def setup_walkin_access(db, monkeypatch):
    from backend.core import deps

    monkeypatch.setattr(deps, "get_db", lambda: db)

    db.shops.insert_one({
        "_id": "shop-001",
        "owner_id": "owner-001",
    })
    db.assignments.insert_one({
        "shopkeeper_id": "keeper-001",
        "shop_id": "shop-001",
    })


def test_walkin_mill_card_initial_stk_requires_login(stk_db):
    db, calls = stk_db
    add_walkin_mill_card_order(db)

    with pytest.raises(HTTPException) as exc:
        payments.mpesa_stk_push(
            {"order_id": "order-stk-001", "phone": "254712345678"},
            user=None,
        )

    assert exc.value.status_code == 401
    assert calls == []
    assert db.payments.count_documents({}) == 0


def test_walkin_mill_card_retry_requires_login(stk_db):
    db, calls = stk_db
    add_walkin_mill_card_order(db)

    with pytest.raises(HTTPException) as exc:
        payments.mpesa_retry(
            {"order_id": "order-stk-001", "phone": "254712345678"},
            user=None,
        )

    assert exc.value.status_code == 401
    assert calls == []
    assert db.payments.count_documents({}) == 0


def test_walkin_mill_card_rejects_wrong_phone(stk_db, monkeypatch):
    db, calls = stk_db
    setup_walkin_access(db, monkeypatch)
    add_walkin_mill_card_order(db)

    keeper = {"_id": "keeper-001", "role": "shopkeeper"}

    with pytest.raises(HTTPException) as exc:
        payments.mpesa_stk_push(
            {"order_id": "order-stk-001", "phone": "254700000000"},
            user=keeper,
        )

    assert exc.value.status_code == 403
    assert calls == []


def test_walkin_mill_card_allows_assigned_shopkeeper(stk_db, monkeypatch):
    db, calls = stk_db
    setup_walkin_access(db, monkeypatch)
    add_walkin_mill_card_order(db)

    keeper = {"_id": "keeper-001", "role": "shopkeeper"}

    response = payments.mpesa_stk_push(
        {"order_id": "order-stk-001", "phone": "254712345678"},
        user=keeper,
    )

    assert response["status"] == "initiated"
    assert len(calls) == 1
    assert calls[0][1] == 125.0


def test_walkin_mill_card_denies_unassigned_shopkeeper(stk_db, monkeypatch):
    db, calls = stk_db
    setup_walkin_access(db, monkeypatch)
    add_walkin_mill_card_order(db)

    keeper = {"_id": "keeper-002", "role": "shopkeeper"}

    with pytest.raises(HTTPException) as exc:
        payments.mpesa_stk_push(
            {"order_id": "order-stk-001", "phone": "254712345678"},
            user=keeper,
        )

    assert exc.value.status_code == 403
    assert calls == []


def test_walkin_mill_card_denies_owner_of_another_shop(stk_db, monkeypatch):
    db, calls = stk_db
    setup_walkin_access(db, monkeypatch)
    add_walkin_mill_card_order(db)

    owner = {"_id": "owner-002", "role": "owner"}

    with pytest.raises(HTTPException) as exc:
        payments.mpesa_stk_push(
            {"order_id": "order-stk-001", "phone": "254712345678"},
            user=owner,
        )

    assert exc.value.status_code == 403
    assert calls == []
