import mongomock
import pytest
from fastapi import HTTPException

from backend.routers import orders as orders_router
from backend.services import inventory


@pytest.fixture
def manual_order_db(monkeypatch):
    client = mongomock.MongoClient()
    db = client["dukani_manual_order_test"]

    monkeypatch.setattr(orders_router, "_get_db", lambda: db)
    monkeypatch.setattr(inventory, "get_db", lambda: db)

    db.shops.insert_one({
        "_id": "shop-001",
        "owner_id": "owner-001",
    })

    yield db
    client.close()


def add_manual_order(db, payment_status="pending_confirmation", **overrides):
    db.products.insert_one({
        "_id": "product-001",
        "shop_id": "shop-001",
        "name": "Test Product",
        "stock": 8,
        "reserved": 2,
    })

    order = {
        "_id": "order-001",
        "shop_id": "shop-001",
        "payment_status": payment_status,
        "status": "pending",
        "stock_reserved": True,
        "stock_restored": False,
        "reservation_committed": False,
        "items": [
            {"product_id": "product-001", "quantity": 2}
        ],
    }
    order.update(overrides)
    db.orders.insert_one(order)


OWNER = {"_id": "owner-001", "role": "owner"}


def test_manual_confirmation_commits_reserved_stock(manual_order_db):
    db = manual_order_db
    add_manual_order(db)

    result = orders_router.confirm_payment("order-001", user=OWNER)

    order = db.orders.find_one({"_id": "order-001"})
    product = db.products.find_one({"_id": "product-001"})

    assert result["payment_status"] == "success"
    assert order["inventory_resolution"] == "committed"
    assert order["reservation_committed"] is True
    assert product["stock"] == 8
    assert product["reserved"] == 0


def test_manual_rejection_restores_reserved_stock(manual_order_db):
    db = manual_order_db
    add_manual_order(db)

    result = orders_router.reject_payment(
        "order-001",
        payload={"reason": "Payment not received"},
        user=OWNER,
    )

    order = db.orders.find_one({"_id": "order-001"})
    product = db.products.find_one({"_id": "product-001"})

    assert result["payment_status"] == "failed"
    assert result["stock_restored"] is True
    assert order["inventory_resolution"] == "restored"
    assert order["stock_restored"] is True
    assert product["stock"] == 10
    assert product["reserved"] == 0


def test_rejection_can_retry_incomplete_stock_restoration(manual_order_db):
    db = manual_order_db
    db.orders.insert_one({
        "_id": "order-001",
        "shop_id": "shop-001",
        "payment_status": "pending_confirmation",
        "status": "pending",
        "stock_reserved": True,
        "stock_restored": False,
        "reservation_committed": False,
        "items": [
            {"product_id": "product-001", "quantity": 2}
        ],
    })

    with pytest.raises(HTTPException) as exc:
        orders_router.reject_payment(
            "order-001", payload={}, user=OWNER
        )

    assert exc.value.status_code == 500

    order = db.orders.find_one({"_id": "order-001"})
    assert order["payment_status"] == "failed"
    assert order["inventory_resolution"] == "restored"
    assert order.get("stock_restored") is not True

    db.products.insert_one({
        "_id": "product-001",
        "shop_id": "shop-001",
        "stock": 8,
        "reserved": 2,
    })

    result = orders_router.reject_payment(
        "order-001", payload={}, user=OWNER
    )

    product = db.products.find_one({"_id": "product-001"})
    order = db.orders.find_one({"_id": "order-001"})

    assert result["stock_restored"] is True
    assert product["stock"] == 10
    assert product["reserved"] == 0
    assert order["stock_restored"] is True


def test_cancelling_unpaid_order_restores_stock(manual_order_db):
    db = manual_order_db
    add_manual_order(
        db,
        payment_status="pending",
        status="pending",
    )

    result = orders_router.update_order_status(
        "order-001",
        payload={"status": "cancelled"},
        user=OWNER,
    )

    order = db.orders.find_one({"_id": "order-001"})
    product = db.products.find_one({"_id": "product-001"})

    assert result["status"] == "cancelled"
    assert order["payment_status"] == "failed"
    assert order["inventory_resolution"] == "restored"
    assert order["stock_restored"] is True
    assert product["stock"] == 10
    assert product["reserved"] == 0


def test_paid_order_cannot_be_cancelled(manual_order_db):
    db = manual_order_db
    add_manual_order(
        db,
        payment_status="success",
        status="paid",
        inventory_resolution="committed",
        reservation_committed=True,
    )

    with pytest.raises(HTTPException) as exc:
        orders_router.update_order_status(
            "order-001",
            payload={"status": "cancelled"},
            user=OWNER,
        )

    assert exc.value.status_code == 400

    order = db.orders.find_one({"_id": "order-001"})
    product = db.products.find_one({"_id": "product-001"})

    assert order["status"] == "paid"
    assert product["stock"] == 8
    assert product["reserved"] == 2


def test_unreviewed_manual_payment_claim_cannot_be_cancelled(manual_order_db):
    db = manual_order_db
    add_manual_order(db)

    with pytest.raises(HTTPException) as exc:
        orders_router.update_order_status(
            "order-001",
            payload={"status": "cancelled"},
            user=OWNER,
        )

    assert exc.value.status_code == 409

    order = db.orders.find_one({"_id": "order-001"})
    product = db.products.find_one({"_id": "product-001"})

    assert order["payment_status"] == "pending_confirmation"
    assert order["status"] == "pending"
    assert product["stock"] == 8
    assert product["reserved"] == 2
