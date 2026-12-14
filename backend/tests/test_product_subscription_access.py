import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from backend.server import app
from backend.db.mongo import get_db


@pytest.fixture(scope="module")
def client():
    return TestClient(app)


@pytest.fixture(scope="module")
def owner_token(client):
    client.post("/api/dev/seed")
    response = client.post(
        "/api/auth/login",
        json={
            "email": "owner.seed@dukani.dev",
            "password": "Dukani@2026",
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


@pytest.fixture
def expired_shop(owner_token):
    db = get_db()
    shop = db.shops.find_one({"slug": "seed-main-shop"})
    assert shop is not None

    subscription = db.subscriptions.find_one({"shop_id": shop["_id"]})
    assert subscription is not None

    old_shop_expiry = shop.get("subscription_end")
    old_sub_expiry = subscription.get("subscription_end")

    expired_at = (
        datetime.now(timezone.utc) - timedelta(days=1)
    ).isoformat()

    db.shops.update_one(
        {"_id": shop["_id"]},
        {"$set": {"subscription_end": expired_at}},
    )
    db.subscriptions.update_one(
        {"shop_id": shop["_id"]},
        {"$set": {"subscription_end": expired_at}},
    )

    yield shop["_id"]

    if old_shop_expiry is not None:
        db.shops.update_one(
            {"_id": shop["_id"]},
            {"$set": {"subscription_end": old_shop_expiry}},
        )
    else:
        db.shops.update_one(
            {"_id": shop["_id"]},
            {"$unset": {"subscription_end": ""}},
        )

    if old_sub_expiry is not None:
        db.subscriptions.update_one(
            {"shop_id": shop["_id"]},
            {"$set": {"subscription_end": old_sub_expiry}},
        )
    else:
        db.subscriptions.update_one(
            {"shop_id": shop["_id"]},
            {"$unset": {"subscription_end": ""}},
        )


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_expired_owner_cannot_create_product(client, owner_token, expired_shop):
    response = client.post(
        "/api/products",
        headers=auth(owner_token),
        data={
            "shop_id": expired_shop,
            "name": "Blocked Product",
            "price": "100",
            "stock": "5",
        },
    )

    assert response.status_code == 403, response.text
    assert get_db().products.count_documents({
        "shop_id": expired_shop,
        "name": "Blocked Product",
    }) == 0


def test_expired_owner_cannot_update_product(client, owner_token, expired_shop):
    product_id = str(uuid.uuid4())
    get_db().products.insert_one({
        "_id": product_id,
        "shop_id": expired_shop,
        "name": "Existing Product",
        "price": 100,
        "stock": 5,
    })

    response = client.put(
        f"/api/products/{product_id}",
        headers=auth(owner_token),
        data={"name": "Changed Product"},
    )

    assert response.status_code == 403, response.text

    saved = get_db().products.find_one({"_id": product_id})
    assert saved["name"] == "Existing Product"


def test_expired_owner_cannot_delete_product(client, owner_token, expired_shop):
    product_id = str(uuid.uuid4())
    get_db().products.insert_one({
        "_id": product_id,
        "shop_id": expired_shop,
        "name": "Protected Product",
        "price": 100,
        "stock": 5,
    })

    response = client.delete(
        f"/api/products/{product_id}",
        headers=auth(owner_token),
    )

    assert response.status_code == 403, response.text
    assert get_db().products.find_one({"_id": product_id}) is not None


def test_expired_owner_can_still_list_products(client, owner_token, expired_shop):
    response = client.get(
        "/api/products",
        params={"shop_id": expired_shop},
        headers=auth(owner_token),
    )

    assert response.status_code == 200, response.text
from uuid import uuid4


def test_expired_owner_can_record_damaged_stock(client, owner_token, expired_shop):
    product_id = str(uuid4())
    get_db().products.insert_one({
        "_id": product_id,
        "shop_id": expired_shop,
        "name": "Damaged Stock Test",
        "price": 100,
        "stock": 10,
    })

    response = client.post(
        "/api/damaged-stock",
        headers=auth(owner_token),
        json={
            "product_id": product_id,
            "qty": 2,
            "reason": "breakage",
        },
    )

    assert response.status_code == 200, response.text

    product = get_db().products.find_one({"_id": product_id})
    assert product["stock"] == 8

    damage = get_db().damaged_stock.find_one({
        "product_id": product_id,
        "shop_id": expired_shop,
    })
    assert damage is not None
    assert damage["qty"] == 2
    assert damage["loss_value"] == 200

def test_expired_owner_cannot_enable_online_selling(client, owner_token, expired_shop):
    db = get_db()
    before = db.shops.find_one({"_id": expired_shop}).get("online_enabled", False)

    response = client.put(
        f"/api/shop/{expired_shop}/online-settings",
        headers=auth(owner_token),
        json={"online_enabled": True, "category": "electronics"},
    )

    assert response.status_code == 403, response.text
    after = db.shops.find_one({"_id": expired_shop}).get("online_enabled", False)
    assert after == before


def test_expired_owner_can_disable_online_selling(client, owner_token, expired_shop):
    db = get_db()
    shop = db.shops.find_one({"_id": expired_shop})
    previous_value = shop.get("online_enabled", False)

    db.shops.update_one(
        {"_id": expired_shop},
        {"$set": {"online_enabled": True}},
    )

    try:
        response = client.put(
            f"/api/shop/{expired_shop}/online-settings",
            headers=auth(owner_token),
            json={"online_enabled": False},
        )

        assert response.status_code == 200, response.text
        saved = db.shops.find_one({"_id": expired_shop})
        assert saved["online_enabled"] is False
    finally:
        db.shops.update_one(
            {"_id": expired_shop},
            {"$set": {"online_enabled": previous_value}},
        )

def test_expired_owner_can_read_and_update_mpesa_settings(
    client, owner_token, expired_shop
):
    db = get_db()
    shop = db.shops.find_one({"_id": expired_shop})

    fields = [
        "mpesa_consumer_key",
        "mpesa_consumer_secret",
        "mpesa_shortcode",
        "mpesa_passkey",
        "mpesa_business_name",
        "mpesa_env",
        "mpesa_till_number",
        "mpesa_paybill_number",
        "mpesa_account_name",
    ]
    original = {field: shop.get(field) for field in fields}

    test_values = {
        "mpesa_consumer_key": "test-consumer-key-1234",
        "mpesa_consumer_secret": "test-consumer-secret-5678",
        "mpesa_shortcode": "123456",
        "mpesa_passkey": "test-passkey-9876",
        "mpesa_business_name": "Test Shop",
        "mpesa_env": "sandbox",
        "mpesa_till_number": "998877",
    }

    try:
        db.shops.update_one(
            {"_id": expired_shop},
            {"$set": test_values},
        )

        read_response = client.get(
            f"/api/shop/{expired_shop}/mpesa-settings",
            headers=auth(owner_token),
        )

        assert read_response.status_code == 200, read_response.text
        settings = read_response.json()
        assert settings["mpesa_configured"] is True
        assert settings["mpesa_till_number"] == "998877"
        assert settings["mpesa_consumer_key_masked"] != test_values["mpesa_consumer_key"]
        assert settings["mpesa_consumer_secret_masked"] != test_values["mpesa_consumer_secret"]
        assert settings["mpesa_passkey_masked"] != test_values["mpesa_passkey"]

        update_response = client.put(
            f"/api/shop/{expired_shop}/mpesa-settings",
            headers=auth(owner_token),
            json={"mpesa_till_number": "112233"},
        )

        assert update_response.status_code == 200, update_response.text
        assert db.shops.find_one({"_id": expired_shop})["mpesa_till_number"] == "112233"

    finally:
        restore = {
            field: value
            for field, value in original.items()
            if value is not None
        }
        unset = {
            field: ""
            for field, value in original.items()
            if value is None
        }

        update = {}
        if restore:
            update["$set"] = restore
        if unset:
            update["$unset"] = unset
        if update:
            db.shops.update_one({"_id": expired_shop}, update)

def test_expired_owner_cannot_restock_product(
    client, owner_token, expired_shop
):
    import uuid

    db = get_db()
    product_id = str(uuid.uuid4())

    db.products.insert_one({
        "_id": product_id,
        "shop_id": expired_shop,
        "name": "Expiry Restock Test",
        "price": 60,
        "buying_price": 20,
        "stock": 10,
        "product_type": "standard",
    })

    response = client.post(
        "/api/inventory/restock",
        headers=auth(owner_token),
        json={
            "product_id": product_id,
            "qty": 5,
            "buying_price": 30,
            "total_cost": 150,
        },
    )

    assert response.status_code == 403, response.text

    saved = db.products.find_one({"_id": product_id})
    assert saved["stock"] == 10
    assert saved["buying_price"] == 20

    assert db.inventory_movements.count_documents({
        "product_id": product_id,
        "type": "RESTOCK",
    }) == 0


def test_expired_owner_can_test_mpesa_without_creating_order_or_changing_stock(
    client, owner_token, expired_shop, monkeypatch
):
    from backend.routers import payments
    import uuid

    db = get_db()
    product_id = str(uuid.uuid4())

    db.products.insert_one({
        "_id": product_id,
        "shop_id": expired_shop,
        "name": "M-Pesa Test Product",
        "price": 100,
        "buying_price": 50,
        "stock": 10,
        "product_type": "standard",
    })

    test_values = {
        "mpesa_consumer_key": "test-consumer-key",
        "mpesa_consumer_secret": "test-consumer-secret",
        "mpesa_shortcode": "123456",
        "mpesa_passkey": "test-passkey",
        "mpesa_env": "sandbox",
    }

    db.shops.update_one(
        {"_id": expired_shop},
        {"$set": test_values},
    )

    orders_before = db.orders.count_documents({})
    calls = {}

    def fake_stk_push(**kwargs):
        calls.update(kwargs)
        return "TEST-CHECKOUT-REF", {
            "ResponseCode": "0",
            "ResponseDescription": "Success",
        }

    monkeypatch.setattr(payments, "_stk_push", fake_stk_push)

    response = client.post(
        f"/api/shop/{expired_shop}/mpesa-settings/test",
        headers=auth(owner_token),
        json={"phone": "254712345678"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["ok"] is True
    assert response.json()["reference"] == "TEST-CHECKOUT-REF"
    assert response.json()["amount"] == 1

    assert calls["order_id"] is None
    assert calls["amount"] == 1
    assert calls["phone"] == "254712345678"
    assert calls["cfg"]["env"] == "sandbox"

    saved_product = db.products.find_one({"_id": product_id})
    assert saved_product["stock"] == 10
    assert db.orders.count_documents({}) == orders_before


def test_expired_owner_can_request_restock_and_link_supplier(
    client, owner_token, expired_shop
):
    import uuid

    db = get_db()
    product_id = str(uuid.uuid4())
    supplier_response = client.post(
    "/api/suppliers",
    headers=auth(owner_token),
    json={"name": "Test Restock Supplier"},
)
    assert supplier_response.status_code == 200, supplier_response.text
    supplier_id = supplier_response.json()["_id"]

    db.products.insert_one({
        "_id": product_id,
        "shop_id": expired_shop,
        "name": "Pending Restock Product",
        "price": 100,
        "buying_price": 50,
        "stock": 10,
        "product_type": "standard",
    })

    request_response = client.post(
        "/api/inventory/restock-request",
        headers=auth(owner_token),
        json={
            "shop_id": expired_shop,
            "product_id": product_id,
            "qty": 5,
        },
    )

    assert request_response.status_code == 200, request_response.text
    assert request_response.json()["request"]["status"] == "pending"

    link_response = client.post(
        "/api/inventory/link-supplier",
        headers=auth(owner_token),
        json={
            "shop_id": expired_shop,
            "supplier_id": supplier_id,
        },
    )

    assert link_response.status_code == 200, link_response.text

    saved_request = db.restock_requests.find_one({
        "shop_id": expired_shop,
        "product_id": product_id,
    })
    assert saved_request is not None
    assert saved_request["qty"] == 5
    assert saved_request["status"] == "pending"

    saved_link = db.shop_suppliers.find_one({
        "shop_id": expired_shop,
        "supplier_id": supplier_id,
    })
    assert saved_link is not None

    saved_product = db.products.find_one({"_id": product_id})
    assert saved_product["stock"] == 10




def test_mill_card_settings(client, owner_token, expired_shop):
    db = get_db()
    original_shop = db.shops.find_one({"_id": expired_shop})
    fields = [
        "mill_cards_enabled",
        "mill_card_value",
        "mill_card_cash_payout",
    ]
    original = {field: original_shop.get(field) for field in fields}

    try:
        db.shops.update_one(
            {"_id": expired_shop},
            {"$unset": {field: "" for field in fields}},
        )

        url = f"/api/shop/{expired_shop}/mill-card-settings"
        headers = auth(owner_token)

        response = client.get(url, headers=headers)
        assert response.status_code == 200, response.text
        assert response.json()["enabled"] is False
        assert response.json()["card_value"] == 60
        assert response.json()["cash_payout"] == 50

        response = client.put(
            url,
            headers=headers,
            json={"enabled": True, "card_value": 70, "cash_payout": 55},
        )
        assert response.status_code == 200, response.text
        assert response.json()["enabled"] is True
        assert response.json()["card_value"] == 70
        assert response.json()["cash_payout"] == 55

        for invalid_payload in (
            {"enabled": "yes"},
            {"card_value": 0},
            {"cash_payout": -1},
            {"card_value": 40, "cash_payout": 50},
        ):
            response = client.put(url, headers=headers, json=invalid_payload)
            assert response.status_code == 400, response.text

    finally:
        restore = {
            field: value
            for field, value in original.items()
            if value is not None
        }
        unset = {
            field: ""
            for field, value in original.items()
            if value is None
        }
        update = {}
        if restore:
            update["$set"] = restore
        if unset:
            update["$unset"] = unset
        if update:
            db.shops.update_one({"_id": expired_shop}, update)
