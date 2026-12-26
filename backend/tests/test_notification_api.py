from datetime import date, datetime, timedelta, timezone

import mongomock
import pytest

from fastapi.testclient import TestClient

from backend.server import app
from backend.core.security import create_access_token
from backend.core import deps
from backend.routers import notifications as notifications_router
from backend.services import stock_analyzer
from backend.tasks import subscription_expiry as expiry_task


@pytest.fixture
def notification_api(monkeypatch):
    mongo = mongomock.MongoClient()
    db = mongo["dukani_notification_api_test"]

    monkeypatch.setattr(deps, "get_db", lambda: db)
    monkeypatch.setattr(notifications_router, "get_db", lambda: db)
    monkeypatch.setattr(stock_analyzer, "get_db", lambda: db)

    client = TestClient(app)

    def add_user(user_id, role):
        db.users.insert_one({
            "_id": user_id,
            "email": f"{user_id}@test.local",
            "role": role,
            "is_active": True,
        })
        token = create_access_token(user_id, role)
        return {"Authorization": f"Bearer {token}"}

    yield db, client, add_user

    client.close()
    mongo.close()


def test_owner_sees_only_notifications_for_owned_shops(notification_api):
    db, client, add_user = notification_api

    owner_a = add_user("owner-a", "owner")
    add_user("owner-b", "owner")

    db.shops.insert_many([
        {"_id": "shop-a", "owner_id": "owner-a"},
        {"_id": "shop-b", "owner_id": "owner-b"},
    ])

    db.notifications.insert_many([
        {
            "_id": "notice-a",
            "shop_id": "shop-a",
            "type": "SUBSCRIPTION_EXPIRY",
            "message": "Your subscription expires soon",
            "read": False,
        },
        {
            "_id": "notice-b",
            "shop_id": "shop-b",
            "type": "SUBSCRIPTION_EXPIRY",
            "message": "Another shop notification",
            "read": False,
        },
    ])

    response = client.get("/api/notifications", headers=owner_a)

    assert response.status_code == 200
    assert [item["_id"] for item in response.json()] == ["notice-a"]


def test_owner_can_mark_own_notification_as_read(notification_api):
    db, client, add_user = notification_api

    owner_headers = add_user("owner-read", "owner")
    db.shops.insert_one({"_id": "shop-read", "owner_id": "owner-read"})
    db.notifications.insert_one({
        "_id": "notice-read",
        "shop_id": "shop-read",
        "read": False,
    })

    response = client.post(
        "/api/notifications/notice-read/read",
        headers=owner_headers,
    )

    assert response.status_code == 200
    assert response.json()["message"] == "Notification marked as read"
    assert db.notifications.find_one(
        {"_id": "notice-read"}
    )["read"] is True


def test_owner_cannot_mark_another_owners_notification_as_read(notification_api):
    db, client, add_user = notification_api

    owner_headers = add_user("owner-one", "owner")
    add_user("owner-two", "owner")

    db.shops.insert_one({"_id": "private-shop", "owner_id": "owner-two"})
    db.notifications.insert_one({
        "_id": "private-notice",
        "shop_id": "private-shop",
        "read": False,
    })

    response = client.post(
        "/api/notifications/private-notice/read",
        headers=owner_headers,
    )

    assert response.status_code == 404
    assert db.notifications.find_one(
        {"_id": "private-notice"}
    )["read"] is False


def test_admin_can_view_notifications_across_shops(notification_api):
    db, client, add_user = notification_api

    admin_headers = add_user("admin-user", "admin")

    db.shops.insert_many([
        {"_id": "shop-one", "owner_id": "owner-one"},
        {"_id": "shop-two", "owner_id": "owner-two"},
    ])

    db.notifications.insert_many([
        {"_id": "admin-notice-one", "shop_id": "shop-one"},
        {"_id": "admin-notice-two", "shop_id": "shop-two"},
    ])

    response = client.get("/api/notifications", headers=admin_headers)

    assert response.status_code == 200
    assert {item["_id"] for item in response.json()} == {
        "admin-notice-one",
        "admin-notice-two",
    }


def test_shopkeeper_cannot_access_owner_notifications(notification_api):
    db, client, add_user = notification_api

    keeper_headers = add_user("shopkeeper-user", "shopkeeper")

    response = client.get("/api/notifications", headers=keeper_headers)

    assert response.status_code == 403



def add_low_stock_product(db, product_id, shop_id):
    db.products.insert_one({
        "_id": product_id,
        "shop_id": shop_id,
        "name": product_id,
        "product_type": "standard",
        "stock": 0,
        "low_stock_threshold": 5,
    })


def test_owner_stock_alerts_are_limited_to_owned_shops(notification_api):
    db, client, add_user = notification_api

    owner_headers = add_user("stock-owner-a", "owner")
    add_user("stock-owner-b", "owner")

    db.shops.insert_many([
        {"_id": "stock-shop-a", "owner_id": "stock-owner-a"},
        {"_id": "stock-shop-b", "owner_id": "stock-owner-b"},
    ])
    add_low_stock_product(db, "product-a", "stock-shop-a")
    add_low_stock_product(db, "product-b", "stock-shop-b")

    response = client.get("/api/notifications/stock", headers=owner_headers)

    assert response.status_code == 200
    assert {item["product_id"] for item in response.json()} == {"product-a"}


def test_admin_stock_alerts_include_all_shops(notification_api):
    db, client, add_user = notification_api

    admin_headers = add_user("stock-admin", "admin")

    db.shops.insert_many([
        {"_id": "admin-stock-shop-a", "owner_id": "stock-owner-a"},
        {"_id": "admin-stock-shop-b", "owner_id": "stock-owner-b"},
    ])
    add_low_stock_product(db, "admin-product-a", "admin-stock-shop-a")
    add_low_stock_product(db, "admin-product-b", "admin-stock-shop-b")

    response = client.get("/api/notifications/stock", headers=admin_headers)

    assert response.status_code == 200
    assert {item["product_id"] for item in response.json()} == {
        "admin-product-a",
        "admin-product-b",
    }


def test_shopkeeper_stock_alerts_require_shop_assignment(notification_api):
    db, client, add_user = notification_api

    keeper_headers = add_user("stock-keeper", "shopkeeper")

    db.shops.insert_many([
        {"_id": "keeper-shop-a", "owner_id": "stock-owner-a"},
        {"_id": "keeper-shop-b", "owner_id": "stock-owner-b"},
    ])
    add_low_stock_product(db, "keeper-product-a", "keeper-shop-a")
    add_low_stock_product(db, "keeper-product-b", "keeper-shop-b")

    unassigned = client.get(
        "/api/notifications/stock",
        headers=keeper_headers,
    )
    assert unassigned.status_code == 200
    assert unassigned.json() == []

    db.assignments.insert_one({
        "_id": "keeper-assignment-a",
        "shopkeeper_id": "stock-keeper",
        "shop_id": "keeper-shop-a",
    })

    assigned = client.get(
        "/api/notifications/stock",
        headers=keeper_headers,
    )
    assert assigned.status_code == 200
    assert {item["product_id"] for item in assigned.json()} == {
        "keeper-product-a"
    }


def test_subscription_reminder_is_visible_to_shop_owner(
    notification_api,
    monkeypatch,
):
    db, client, add_user = notification_api
    owner_headers = add_user("expiry-owner", "owner")

    today = date(2026, 11, 28)
    expiry = datetime.combine(
        today + timedelta(days=7),
        datetime.min.time(),
        tzinfo=timezone.utc,
    )

    db.shops.insert_one({
        "_id": "expiry-shop",
        "owner_id": "expiry-owner",
        "name": "Expiry Test Shop",
        "subscription_plan": "pos",
        "subscription_status": "active",
        "subscription_end": expiry.isoformat(),
    })

    monkeypatch.setattr(expiry_task, "get_db", lambda: db)

    result = expiry_task.run_subscription_expiry_reminders(today=today)

    assert result == {
        "created": 1,
        "skipped": 0,
        "emails_sent": 0,
        "emails_failed": 0,
    }

    response = client.get(
        "/api/notifications",
        headers=owner_headers,
    )

    assert response.status_code == 200
    reminders = [
        item for item in response.json()
        if item.get("type") == "SUBSCRIPTION_EXPIRY"
    ]
    assert len(reminders) == 1
    assert reminders[0]["shop_id"] == "expiry-shop"
    assert reminders[0]["reminder_days"] == 7
    assert "7 days" in reminders[0]["message"]

