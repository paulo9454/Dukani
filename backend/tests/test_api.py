
import os

if os.getenv("RUNNING_TESTS") == "1":
    os.environ["TESTING"] = "1"
    os.environ["DB_NAME"] = "dukani_test"

from fastapi.testclient import TestClient
from backend.server import app
from backend.db.mongo import reset_db, get_db
from backend.middleware.rate_limit import reset_rate_limits

client = TestClient(app)


def auth_headers(email: str, role: str):
    register = client.post(
        "/api/auth/register",
        json={
            "email": email,
            "password": "Passw0rd!",
            "full_name": role,
            "role": role,
            "device_id": f"test-device-{email}" if role == "owner" else None,
        },
    )
    token = register.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def setup_function():
    reset_db()
    reset_rate_limits()


def test_auth_and_shop_creation_and_assignment():
    owner_h = auth_headers("owner@dukani.dev", "owner")
    shopkeeper_h = auth_headers("keeper@dukani.dev", "shopkeeper")

    response = client.post(
        "/api/owner/shops",
        headers=owner_h,
        json={
            "name": "Main",
            "device_id": "test-device-owner@dukani.dev",
        },
    )
    assert response.status_code == 200, response.text
    shop_id = response.json()["shop"]["_id"]

    db = get_db()
    staff = db.users.find_one({"email": "keeper@dukani.dev"})
    assert staff is not None

    assign = client.post(
        f"/api/owner/shops/{shop_id}/shopkeepers/{staff['_id']}",
        headers=owner_h,
    )
    assert assign.status_code == 200, assign.text

    my_shops = client.get("/api/shop/my", headers=shopkeeper_h)
    assert my_shops.status_code == 200, my_shops.text
    assert shop_id in [shop["_id"] for shop in my_shops.json()]

def test_stock_checkout_and_idempotency():
    owner_h = auth_headers("owner2@dukani.dev", "owner")

    shop_response = client.post(
        "/api/owner/shops",
        headers=owner_h,
        json={
            "name": "Shop",
            "device_id": "test-device-owner2@dukani.dev",
        },
    )
    assert shop_response.status_code == 200, shop_response.text
    shop = shop_response.json()["shop"]

    product_response = client.post(
        "/api/products",
        headers=owner_h,
        data={
            "shop_id": shop["_id"],
            "name": "Phone",
            "price": 100,
            "stock": 5,
            "description": "",
            "is_public": True,
        },
    )
    assert product_response.status_code == 200, product_response.text
    product = product_response.json()

    checkout_payload = {
        "shop_id": shop["_id"],
        "items": [{"product_id": product["_id"], "quantity": 2}],
        "payment_method": "cash",
        "customer_info": {
            "name": "Test Customer",
            "phone": "0712345678",
        },
    }

    first = client.post("/api/orders/create", json=checkout_payload)
    assert first.status_code == 200, first.text

    second = client.post("/api/orders/create", json=checkout_payload)
    assert second.status_code == 429, second.text

    db = get_db()
    assert db.orders.count_documents({"shop_id": shop["_id"]}) == 1


def test_subscription_gating_pos_blocks_online_and_online_plan_allows():
    owner_h = auth_headers("owner3@dukani.dev", "owner")

    shop_response = client.post(
        "/api/owner/shops",
        headers=owner_h,
        json={
            "name": "Subscription Test",
            "device_id": "test-device-owner3@dukani.dev",
        },
    )
    assert shop_response.status_code == 200, shop_response.text
    shop = shop_response.json()["shop"]
    shop_id = shop["_id"]

    product_response = client.post(
        "/api/products",
        headers=owner_h,
        data={
            "shop_id": shop_id,
            "name": "Tablet",
            "price": 50,
            "stock": 3,
            "description": "",
            "is_public": "true",
        },
    )
    assert product_response.status_code == 200, product_response.text
    product = product_response.json()

    db = get_db()
    subscription = {
        "shop_id": shop_id,
        "plan": "pos",
        "status": "active",
        "is_paid": True,
        "subscription_end": "2099-01-01T00:00:00+00:00",
    }
    db.subscriptions.update_one(
        {"shop_id": shop_id},
        {"$set": subscription},
        upsert=True,
    )

    checkout_payload = {
        "shop_id": shop_id,
        "items": [{"product_id": product["_id"], "quantity": 1}],
        "payment_method": "cash",
        "customer_info": {
            "name": "Test Customer",
            "phone": "0712345678",
        },
    }

    blocked = client.post("/api/orders/create", json=checkout_payload)
    assert blocked.status_code == 403, blocked.text

    db.subscriptions.update_one(
        {"shop_id": shop_id},
        {"$set": {"plan": "pos_online"}},
    )

    allowed = client.post("/api/orders/create", json=checkout_payload)
    assert allowed.status_code == 200, allowed.text

def test_shopkeeper_pos_flow_and_customer_order_isolation():
    owner_h = auth_headers("owner4@dukani.dev", "owner")
    shopkeeper_h = auth_headers("keeper2@dukani.dev", "shopkeeper")

    shop_response = client.post(
        "/api/owner/shops",
        headers=owner_h,
        json={
            "name": "Ops",
            "device_id": "test-device-owner4@dukani.dev",
        },
    )
    assert shop_response.status_code == 200, shop_response.text
    shop_id = shop_response.json()["shop"]["_id"]

    db = get_db()
    keeper = db.users.find_one({"email": "keeper2@dukani.dev"})
    assert keeper is not None

    assignment = client.post(
        f"/api/owner/shops/{shop_id}/shopkeepers/{keeper['_id']}",
        headers=owner_h,
    )
    assert assignment.status_code == 200, assignment.text

    product_response = client.post(
        "/api/products",
        headers=owner_h,
        data={
            "shop_id": shop_id,
            "name": "Mouse",
            "price": 10,
            "stock": 9,
            "description": "",
            "is_public": "true",
        },
    )
    assert product_response.status_code == 200, product_response.text
    product_id = product_response.json()["_id"]

    pos = client.post(
        "/api/orders/checkout",
        headers=shopkeeper_h,
        json={
            "shop_id": shop_id,
            "items": [{"product_id": product_id, "qty": 2}],
            "payment_provider": "Cash",
            "payment_method": "cash",
            "idempotency_key": "idem-pos-keeper",
        },
    )
    assert pos.status_code == 200, pos.text

    def place_guest_order(phone):
        return client.post(
            "/api/orders/create",
            json={
                "shop_id": shop_id,
                "items": [{"product_id": product_id, "quantity": 1}],
                "payment_method": "cash",
                "customer_info": {
                    "name": "Test Customer",
                    "phone": phone,
                },
            },
        )

    order1 = place_guest_order("0711111111")
    assert order1.status_code == 200, order1.text

    order2 = place_guest_order("0722222222")
    assert order2.status_code == 200, order2.text

    order1_id = order1.json()["order_id"]

    correct_contact = client.get(
        f"/api/orders/track/{order1_id}",
        params={"contact": "0711111111"},
    )
    assert correct_contact.status_code == 200, correct_contact.text

    wrong_contact = client.get(
        f"/api/orders/track/{order1_id}",
        params={"contact": "0722222222"},
    )
    assert wrong_contact.status_code == 403, wrong_contact.text


def test_owner_can_create_multiple_shops_and_assign_shopkeeper_to_each():
    owner_h = auth_headers("owner5@dukani.dev", "owner")
    shopkeeper_h = auth_headers("keeper3@dukani.dev", "shopkeeper")

    def create_shop(name):
        response = client.post(
            "/api/owner/shops",
            headers=owner_h,
            json={
                "name": name,
                "device_id": "test-device-owner5@dukani.dev",
            },
        )
        assert response.status_code == 200, response.text
        return response.json()["shop"]["_id"]

    shop1_id = create_shop("Branch A")
    shop2_id = create_shop("Branch B")

    db = get_db()
    keeper = db.users.find_one({"email": "keeper3@dukani.dev"})
    assert keeper is not None

    for shop_id in (shop1_id, shop2_id):
        assignment = client.post(
            f"/api/owner/shops/{shop_id}/shopkeepers/{keeper['_id']}",
            headers=owner_h,
        )
        assert assignment.status_code == 200, assignment.text

    shops_view = client.get("/api/shop/my", headers=shopkeeper_h)
    assert shops_view.status_code == 200, shops_view.text

    assigned_ids = {shop["_id"] for shop in shops_view.json()}
    assert shop1_id in assigned_ids
    assert shop2_id in assigned_ids


def test_credit_checkout_creates_ledger_and_history():
    owner_h = auth_headers("owner6@dukani.dev", "owner")

    shop_response = client.post(
        "/api/owner/shops",
        headers=owner_h,
        json={
            "name": "Credit Shop",
            "device_id": "test-device-owner6@dukani.dev",
        },
    )
    assert shop_response.status_code == 200, shop_response.text
    shop = shop_response.json()["shop"]
    shop_id = shop["_id"]

    product_response = client.post(
        "/api/products",
        headers=owner_h,
        data={
            "shop_id": shop_id,
            "name": "TV",
            "price": 300,
            "stock": 4,
            "description": "",
            "is_public": "true",
        },
    )
    assert product_response.status_code == 200, product_response.text
    product = product_response.json()

    customer_response = client.post(
        "/api/credit-customers",
        headers=owner_h,
        json={
            "name": "Credit Customer",
            "phone": "0712345678",
            "shop_id": shop_id,
        },
    )
    assert customer_response.status_code == 200, customer_response.text
    customer = customer_response.json()

    checkout = client.post(
        "/api/orders/checkout",
        headers=owner_h,
        json={
            "shop_id": shop_id,
            "items": [{"product_id": product["_id"], "qty": 1}],
            "payment_provider": "Ledger",
            "payment_method": "credit",
            "idempotency_key": "idem-credit-1",
            "payment_meta": {
                "credit_customer_id": customer["_id"],
            },
        },
    )
    assert checkout.status_code == 200, checkout.text

    db = get_db()

    ledger = db.credit_customers.find_one({"_id": customer["_id"]})
    assert ledger is not None
    assert ledger["debt_balance"] == 300
    assert ledger["balance"] == 300

    transactions = list(
        db.customer_account_transactions.find({
            "account_id": customer["_id"],
            "type": "pos_credit_sale",
        })
    )
    assert len(transactions) == 1
    assert transactions[0]["amount"] == 300

def test_credit_checkout_failure_restores_stock_and_allows_retry(monkeypatch):
    from fastapi import HTTPException
    import backend.services.checkout as checkout_service

    owner_h = auth_headers("owner-credit-failure@dukani.dev", "owner")

    shop_response = client.post(
        "/api/owner/shops",
        headers=owner_h,
        json={
            "name": "Credit Failure Shop",
            "device_id": "test-device-owner-credit-failure@dukani.dev",
        },
    )
    assert shop_response.status_code == 200, shop_response.text
    shop_id = shop_response.json()["shop"]["_id"]

    product_response = client.post(
        "/api/products",
        headers=owner_h,
        data={
            "shop_id": shop_id,
            "name": "Credit Failure Product",
            "price": 300,
            "stock": 4,
            "description": "",
            "is_public": "true",
        },
    )
    assert product_response.status_code == 200, product_response.text
    product_id = product_response.json()["_id"]

    customer_response = client.post(
        "/api/credit-customers",
        headers=owner_h,
        json={
            "name": "Failure Test Customer",
            "phone": "0712345678",
            "shop_id": shop_id,
        },
    )
    assert customer_response.status_code == 200, customer_response.text
    customer_id = customer_response.json()["_id"]

    original_apply = checkout_service.apply_credit_sale_to_account

    def fail_account_application(*args, **kwargs):
        raise HTTPException(
            status_code=503,
            detail="Simulated customer account failure",
        )

    monkeypatch.setattr(
        checkout_service,
        "apply_credit_sale_to_account",
        fail_account_application,
    )

    failed_checkout = client.post(
        "/api/orders/checkout",
        headers=owner_h,
        json={
            "shop_id": shop_id,
            "items": [{"product_id": product_id, "qty": 1}],
            "payment_provider": "Ledger",
            "payment_method": "credit",
            "idempotency_key": "idem-credit-failure-1",
            "payment_meta": {
                "credit_customer_id": customer_id,
            },
        },
    )

    assert failed_checkout.status_code == 503, failed_checkout.text

    db = get_db()

    failed_order = db.orders.find_one({
        "shop_id": shop_id,
        "credit_customer_id": customer_id,
        "checkout_failure.stage": "customer_account_application",
    })

    assert failed_order is not None
    assert failed_order["payment_status"] == "failed"
    assert failed_order["status"] == "cancelled"
    assert failed_order["inventory_resolution"] == "restored"
    assert failed_order["stock_restored"] is True

    product_after_failure = db.products.find_one({"_id": product_id})
    assert product_after_failure["stock"] == 4
    assert product_after_failure["reserved"] == 0

    assert db.customer_account_transactions.count_documents({
        "account_id": customer_id,
        "type": "pos_credit_sale",
    }) == 0

    assert db.idempotency_keys.find_one({
        "key": "idem-credit-failure-1",
    }) is None

    # Retry using the real account service and a fresh idempotency key.
    monkeypatch.setattr(
        checkout_service,
        "apply_credit_sale_to_account",
        original_apply,
    )

    retry = client.post(
        "/api/orders/checkout",
        headers=owner_h,
        json={
            "shop_id": shop_id,
            "items": [{"product_id": product_id, "qty": 1}],
            "payment_provider": "Ledger",
            "payment_method": "credit",
            "idempotency_key": "idem-credit-retry-1",
            "payment_meta": {
                "credit_customer_id": customer_id,
            },
        },
    )

    assert retry.status_code == 200, retry.text
    assert retry.json()["order_id"] != failed_order["_id"]

    account = db.credit_customers.find_one({"_id": customer_id})
    assert account["debt_balance"] == 300

    assert db.customer_account_transactions.count_documents({
        "account_id": customer_id,
        "type": "pos_credit_sale",
    }) == 1


def test_damaged_stock_reduces_inventory_and_updates_dashboard():
    owner_h = auth_headers("owner7@dukani.dev", "owner")
    shop_response = client.post(
        "/api/owner/shops",
        headers=owner_h,
        json={
            "name": "Damage Shop",
            "subscription_plan": "online",
            "device_id": "test-device-owner7@dukani.dev",
        },
    )
    assert shop_response.status_code == 200, shop_response.text
    shop = shop_response.json()["shop"]
    product_response = client.post(
        "/api/products",
        headers=owner_h,
        data={
            "shop_id": shop["_id"],
            "name": "Bottle",
            "price": 5,
            "stock": 10,
            "description": "",
        },
    )
    assert product_response.status_code == 200, product_response.text
    product = product_response.json()

    damage = client.post("/api/damaged-stock", headers=owner_h, json={"product_id": product["_id"], "qty": 2, "reason": "breakage"})
    assert damage.status_code == 200

    product_after = client.get("/api/products", headers=owner_h).json()
    row = [p for p in product_after if p["_id"] == product["_id"]][0]
    assert row["stock"] == 8

    history = client.get("/api/damaged-stock", headers=owner_h)
    assert history.status_code == 200
    records = history.json()
    record = next(item for item in records if item["product_id"] == product["_id"])
    assert record["qty"] == 2


def test_suppliers_owner_only_and_linking_products():
    owner_h = auth_headers("owner8@dukani.dev", "owner")
    shopkeeper_h = auth_headers("keeper8@dukani.dev", "shopkeeper")
    shop_response = client.post("/api/owner/shops", headers=owner_h, json={"name": "Supply Shop", "subscription_plan": "online", "device_id": "test-device-owner8@dukani.dev"})
    assert shop_response.status_code == 200, f"Shop creation failed: {shop_response.status_code} {shop_response.text}"
    shop = shop_response.json()["shop"]
    product_response = client.post(
        "/api/products",
        headers=owner_h,
        data={"shop_id": shop["_id"], "name": "Cable", "price": "12", "stock": "20", "description": ""},
    )
    assert product_response.status_code == 200, f"Product creation failed: {product_response.status_code} {product_response.text}"
    product = product_response.json()

    denied = client.post("/api/suppliers", headers=shopkeeper_h, json={"name": "No Access"})
    assert denied.status_code == 403

    supplier = client.post("/api/suppliers", headers=owner_h, json={"name": "Acme Supplies", "contact": "acme@example.com"})
    assert supplier.status_code == 200

    linked = client.put(f"/api/suppliers/{supplier.json()['_id']}/link-product/{product['_id']}", headers=owner_h)
    assert linked.status_code == 200
    assert product["_id"] in linked.json()["product_ids"]


def test_stock_notifications_endpoint_returns_alerts():
    owner_h = auth_headers("owner9@dukani.dev", "owner")

    shop_response = client.post(
        "/api/owner/shops",
        headers=owner_h,
        json={
            "name": "Alert Shop",
            "device_id": "test-device-owner9@dukani.dev",
        },
    )
    assert shop_response.status_code == 200, shop_response.text
    shop_id = shop_response.json()["shop"]["_id"]

    product_response = client.post(
        "/api/products",
        headers=owner_h,
        data={
            "shop_id": shop_id,
            "name": "Low Item",
            "price": 7,
            "stock": 1,
            "description": "",
            "low_stock_threshold": 5,
        },
    )
    assert product_response.status_code == 200, product_response.text

    alerts = client.get("/api/notifications/stock", headers=owner_h)
    assert alerts.status_code == 200, alerts.text
    assert any(a["type"] == "low_stock" for a in alerts.json())


def test_seed_endpoint_creates_multi_shop_and_allocations():
    seeded = client.post("/api/dev/seed")
    assert seeded.status_code == 200
    payload = seeded.json()
    assert payload["owner_email"] == "owner.seed@dukani.dev"

    login = client.post("/api/auth/login", json={"email": "owner.seed@dukani.dev", "password": "Dukani@2026"})
    assert login.status_code == 200
    owner_h = {"Authorization": f"Bearer {login.json()['access_token']}"}

    shops = client.get("/api/shop/my", headers=owner_h)
    assert shops.status_code == 200
    assert len(shops.json()) >= 2


def test_owner_assigns_multiple_shopkeepers_and_views_assignments():
    owner_h = auth_headers("owner10@dukani.dev", "owner")
    k1_h = auth_headers("keeper10a@dukani.dev", "shopkeeper")
    k2_h = auth_headers("keeper10b@dukani.dev", "shopkeeper")

    _ = k1_h, k2_h

    shop_response = client.post(
        "/api/owner/shops",
        headers=owner_h,
        json={
            "name": "Bulk Shop",
            "device_id": "test-device-owner10@dukani.dev",
        },
    )
    assert shop_response.status_code == 200, shop_response.text
    shop_id = shop_response.json()["shop"]["_id"]

    db = get_db()
    k1 = db.users.find_one({"email": "keeper10a@dukani.dev"})["_id"]
    k2 = db.users.find_one({"email": "keeper10b@dukani.dev"})["_id"]

    for keeper_id in (k1, k2):
        assignment = client.post(
            f"/api/owner/shops/{shop_id}/shopkeepers/{keeper_id}",
            headers=owner_h,
        )
        assert assignment.status_code == 200, assignment.text

    view = client.get(
        f"/api/owner/shops/{shop_id}/assignments",
        headers=owner_h,
    )
    assert view.status_code == 200, view.text

    assigned_ids = {
        item["shopkeeper_id"]
        for item in view.json()["assignments"]
    }
    assert k1 in assigned_ids
    assert k2 in assigned_ids


def test_refresh_token_flow():
    reg = client.post(
        "/api/auth/register",
        json={
            "email": "refresh@dukani.dev",
            "password": "Passw0rd!",
            "full_name": "Refresh Owner",
            "role": "owner",
            "device_id": "test-device-refresh@dukani.dev",
        },
    )
    assert reg.status_code == 200, reg.text

    refresh_token = reg.json()["refresh_token"]
    assert refresh_token

    refreshed = client.post(
        "/api/auth/refresh",
        json={"refresh_token": refresh_token},
    )
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["access_token"]


def test_rate_limiting_on_login():
    for _ in range(10):
        r = client.post('/api/auth/login', json={"email": "none@dukani.dev", "password": "wrong"})
        assert r.status_code == 401
    limited = client.post('/api/auth/login', json={"email": "none@dukani.dev", "password": "wrong"})
    assert limited.status_code == 429


def test_idempotency_header_for_pos_checkout():
    owner_h = auth_headers("owner-header@dukani.dev", "owner")

    shop_response = client.post(
        "/api/owner/shops",
        headers=owner_h,
        json={
            "name": "Header Shop",
            "device_id": "test-device-owner-header@dukani.dev",
        },
    )
    assert shop_response.status_code == 200, shop_response.text
    shop_id = shop_response.json()["shop"]["_id"]

    product_response = client.post(
        "/api/products",
        headers=owner_h,
        data={
            "shop_id": shop_id,
            "name": "Headset",
            "price": 25,
            "stock": 5,
            "description": "",
            "is_public": "true",
        },
    )
    assert product_response.status_code == 200, product_response.text
    product_id = product_response.json()["_id"]

    headers = {
        **owner_h,
        "Idempotency-Key": "hdr-pos-1234",
    }
    payload = {
        "shop_id": shop_id,
        "items": [{"product_id": product_id, "qty": 1}],
        "payment_provider": "Cash",
        "payment_method": "cash",
    }

    first = client.post(
        "/api/orders/checkout",
        headers=headers,
        json=payload,
    )
    assert first.status_code == 200, first.text

    second = client.post(
        "/api/orders/checkout",
        headers=headers,
        json=payload,
    )
    assert second.status_code == 200, second.text

    assert first.json()["order_id"] == second.json()["order_id"]

    db = get_db()
    assert db.orders.count_documents({"shop_id": shop_id}) == 1

    product_after = db.products.find_one({"_id": product_id})
    assert product_after["stock"] == 4


def test_mpesa_validation_requires_meta():
    owner_h = auth_headers("owner-mpesa@dukani.dev", "owner")

    shop_response = client.post(
        "/api/owner/shops",
        headers=owner_h,
        json={
            "name": "Mpesa Shop",
            "subscription_plan": "online",
            "device_id": "test-device-owner-mpesa@dukani.dev",
        },
    )
    assert shop_response.status_code == 200, shop_response.text
    shop_id = shop_response.json()["shop"]["_id"]

    bad = client.post(
        "/api/orders/create",
        json={
            "shop_id": shop_id,
            "items": [{"product_id": "unused-product", "qty": 1}],
            "payment_method": "mpesa",
            "customer_info": {
                "name": "Test Customer",
                "phone": "0700000000",
            },
        },
    )

    assert bad.status_code == 400, bad.text
    assert "M-Pesa is not configured" in bad.json()["detail"]

# ---------------------------------------------------------------------------
def _setup_individual_mill_card_api_test(email):
    owner_h = auth_headers(email, "owner")

    shop_response = client.post(
        "/api/owner/shops",
        headers=owner_h,
        json={
            "name": "Mill Card API Test Shop",
            "device_id": f"test-device-{email}",
        },
    )
    assert shop_response.status_code == 200, shop_response.text
    shop = shop_response.json()["shop"]

    settings_response = client.put(
        f"/api/shop/{shop['_id']}/mill-card-settings",
        headers=owner_h,
        json={
            "enabled": True,
            "card_value": 60,
            "cash_payout": 50,
        },
    )
    assert settings_response.status_code == 200, settings_response.text

    credit_response = client.post(
        "/api/credits/manual-create",
        headers=owner_h,
        json={
            "customer_name": "Mill Card Test Customer",
            "shop_id": shop["_id"],
            "total_amount": 100,
            "amount_paid": 80,
        },
    )
    assert credit_response.status_code == 200, credit_response.text

    return owner_h, shop, credit_response.json()


def test_individual_mill_card_api_accepts_batch_using_shop_settings():
    owner_h, shop, credit = _setup_individual_mill_card_api_test(
        "mill-card-api-batch@dukani.dev"
    )

    response = client.post(
        f"/api/credits/{credit['_id']}/accept-mill-cards",
        headers=owner_h,
        json={
            "cards": [
                {"serial_number": "API-MC-001", "issue_date": "2026-12-10"},
                {"serial_number": "API-MC-002", "issue_date": "2026-12-11"},
            ],
        },
    )

    assert response.status_code == 200, response.text
    result = response.json()

    assert result["card_count"] == 2
    assert result["total_value"] == 120
    assert result["batch_id"]
    assert result["submission_deadline"]
    assert result["cash_payout_per_card"] == 50

    db = get_db()
    saved_cards = list(
        db.mill_cards.find({"account_id": credit["_id"]}).sort(
            "serial_number", 1
        )
    )

    assert len(saved_cards) == 2
    assert [card["serial_number"] for card in saved_cards] == [
        "API-MC-001",
        "API-MC-002",
    ]
    assert all(card["face_value"] == 60 for card in saved_cards)
    assert all(card["cash_payout"] == 50 for card in saved_cards)
    assert all(card["shop_id"] == shop["_id"] for card in saved_cards)
    assert all(card["batch_id"] == result["batch_id"] for card in saved_cards)


def test_individual_mill_card_api_rejects_duplicate_serial():
    owner_h, _, credit = _setup_individual_mill_card_api_test(
        "mill-card-api-duplicate@dukani.dev"
    )
    url = f"/api/credits/{credit['_id']}/accept-mill-cards"

    first = client.post(
        url,
        headers=owner_h,
        json={
            "cards": [
                {"serial_number": "API-MC-DUP-001", "issue_date": "2026-12-10"}
            ],
        },
    )
    assert first.status_code == 200, first.text

    second = client.post(
        url,
        headers=owner_h,
        json={
            "cards": [
                {"serial_number": " api-mc-dup-001 ", "issue_date": "2026-12-11"}
            ],
        },
    )

    assert second.status_code == 409, second.text
    assert get_db().mill_cards.count_documents({}) == 1


def test_individual_mill_card_api_rejects_cards_when_disabled():
    owner_h, shop, credit = _setup_individual_mill_card_api_test(
        "mill-card-api-disabled@dukani.dev"
    )

    settings_response = client.put(
        f"/api/shop/{shop['_id']}/mill-card-settings",
        headers=owner_h,
        json={"enabled": False},
    )
    assert settings_response.status_code == 200, settings_response.text

    response = client.post(
        f"/api/credits/{credit['_id']}/accept-mill-cards",
        headers=owner_h,
        json={
            "cards": [
                {"serial_number": "API-MC-DISABLED-001", "issue_date": "2026-12-10"}
            ],
        },
    )

    assert response.status_code == 400, response.text
    assert get_db().mill_cards.count_documents({}) == 0


def test_individual_mill_card_api_rejects_invalid_issue_date():
    owner_h, _, credit = _setup_individual_mill_card_api_test(
        "mill-card-api-date@dukani.dev"
    )

    response = client.post(
        f"/api/credits/{credit['_id']}/accept-mill-cards",
        headers=owner_h,
        json={
            "cards": [
                {"serial_number": "API-MC-BAD-DATE", "issue_date": "not-a-date"}
            ],
        },
    )

    assert response.status_code == 400, response.text
    assert get_db().mill_cards.count_documents({}) == 0

def _setup_walkin_mill_card_pos_test(email):
    owner_h = auth_headers(email, "owner")
    keeper_email = email.replace("@", ".keeper@")
    keeper_h = auth_headers(keeper_email, "shopkeeper")

    shop_response = client.post(
        "/api/owner/shops",
        headers=owner_h,
        json={
            "name": "Walk-in Mill Card Test Shop",
            "device_id": f"test-device-{email}",
        },
    )
    assert shop_response.status_code == 200, shop_response.text
    shop_id = shop_response.json()["shop"]["_id"]

    settings_response = client.put(
        f"/api/shop/{shop_id}/mill-card-settings",
        headers=owner_h,
        json={
            "enabled": True,
            "card_value": 60,
            "cash_payout": 50,
        },
    )
    assert settings_response.status_code == 200, settings_response.text

    db = get_db()
    keeper = db.users.find_one({"email": keeper_email})
    assert keeper is not None

    assignment = client.post(
        f"/api/owner/shops/{shop_id}/shopkeepers/{keeper['_id']}",
        headers=owner_h,
    )
    assert assignment.status_code == 200, assignment.text

    product_response = client.post(
        "/api/products",
        headers=owner_h,
        data={
            "shop_id": shop_id,
            "name": "Walk-in Test Product",
            "price": 10,
            "stock": 20,
            "description": "",
            "is_public": "true",
        },
    )
    assert product_response.status_code == 200, product_response.text

    return owner_h, keeper_h, shop_id, product_response.json()["_id"]

def test_walkin_mill_card_covers_sale_and_returns_cash_change():
    _, keeper_h, shop_id, product_id = _setup_walkin_mill_card_pos_test(
        "walkin-mill-card-change@dukani.dev"
    )

    response = client.post(
        "/api/orders/checkout",
        headers=keeper_h,
        json={
            "shop_id": shop_id,
            "items": [{"product_id": product_id, "qty": 2}],
            "payment_provider": "Cash",
            "payment_method": "mill_card",
            "idempotency_key": "walkin-mc-change-001",
            "payment_meta": {
                "mill_card_count": 1,
            },
        },
    )

    assert response.status_code == 200, response.text
    result = response.json()

    assert result["total"] == 20
    assert result["payment_status"] == "confirmed"

    redemption = result["mill_card_redemption"]
    assert redemption["card_count"] == 1
    assert redemption["card_value"] == 60
    assert redemption["card_total"] == 60
    assert redemption["sale_total"] == 20
    assert redemption["cash_change"] == 40
    assert redemption["shortfall"] == 0

    db = get_db()
    order = db.orders.find_one({"_id": result["order_id"]})

    assert order is not None
    assert order["total"] == 20
    assert order["payment_method"] == "mill_card"
    assert order["mill_card_redemption"]["cash_change"] == 40

def test_walkin_mill_card_exact_sale_requires_no_change():
    _, keeper_h, shop_id, product_id = _setup_walkin_mill_card_pos_test(
        "walkin-mill-card-exact@dukani.dev"
    )

    response = client.post(
        "/api/orders/checkout",
        headers=keeper_h,
        json={
            "shop_id": shop_id,
            "items": [{"product_id": product_id, "qty": 6}],
            "payment_provider": "Cash",
            "payment_method": "mill_card",
            "idempotency_key": "walkin-mc-exact-001",
            "payment_meta": {
                "mill_card_count": 1,
            },
        },
    )

    assert response.status_code == 200, response.text
    result = response.json()

    assert result["total"] == 60
    assert result["payment_status"] == "confirmed"

    redemption = result["mill_card_redemption"]
    assert redemption["card_count"] == 1
    assert redemption["card_total"] == 60
    assert redemption["cash_change"] == 0
    assert redemption["shortfall"] == 0

def test_walkin_mill_card_cash_shortfall():
    _, keeper_h, shop_id, product_id = _setup_walkin_mill_card_pos_test(
        "walkin-mill-card-cash-shortfall@dukani.dev"
    )

    response = client.post(
        "/api/orders/checkout",
        headers=keeper_h,
        json={
            "shop_id": shop_id,
            "items": [{"product_id": product_id, "qty": 8}],
            "payment_provider": "Cash",
            "payment_method": "mill_card",
            "idempotency_key": "walkin-mc-cash-shortfall-001",
            "payment_meta": {
                "mill_card_count": 1,
                "shortfall_method": "cash",
                "cash_received": 50,
            },
        },
    )

    assert response.status_code == 200, response.text
    result = response.json()

    assert result["total"] == 80
    assert result["payment_status"] == "confirmed"

    redemption = result["mill_card_redemption"]
    assert redemption["card_total"] == 60
    assert redemption["cash_change"] == 0
    assert redemption["shortfall"] == 20
    assert redemption["shortfall_method"] == "cash"
    assert redemption["cash_shortfall_received"] == 50
    assert redemption["cash_shortfall_change"] == 30

def test_walkin_mill_card_mpesa_shortfall_stays_pending():
    _, keeper_h, shop_id, product_id = _setup_walkin_mill_card_pos_test(
        "walkin-mill-card-mpesa-shortfall@dukani.dev"
    )

    response = client.post(
        "/api/orders/checkout",
        headers=keeper_h,
        json={
            "shop_id": shop_id,
            "items": [{"product_id": product_id, "qty": 8}],
            "payment_provider": "M-Pesa",
            "payment_method": "mill_card",
            "idempotency_key": "walkin-mc-mpesa-shortfall-001",
            "payment_meta": {
                "mill_card_count": 1,
                "shortfall_method": "mpesa",
                "phone_number": "0712345678",
            },
        },
    )

    assert response.status_code == 200, response.text
    result = response.json()

    assert result["total"] == 80
    assert result["payment_status"] == "pending"
    assert result["mpesa_due"] == 20
    assert result["payment_provider"] == "mpesa"

    redemption = result["mill_card_redemption"]
    assert redemption["card_total"] == 60
    assert redemption["shortfall"] == 20
    assert redemption["shortfall_method"] == "mpesa"

    db = get_db()
    order = db.orders.find_one({"_id": result["order_id"]})

    assert order["payment_status"] == "pending"
    assert order["mpesa_due"] == 20
    assert order["payment_method"] == "mill_card"

def test_walkin_mill_card_rejected_when_feature_disabled():
    owner_h, keeper_h, shop_id, product_id = _setup_walkin_mill_card_pos_test(
        "walkin-mill-card-disabled@dukani.dev"
    )

    settings_response = client.put(
        f"/api/shop/{shop_id}/mill-card-settings",
        headers=owner_h,
        json={
            "enabled": False,
            "card_value": 60,
            "cash_payout": 50,
        },
    )
    assert settings_response.status_code == 200, settings_response.text

    response = client.post(
        "/api/orders/checkout",
        headers=keeper_h,
        json={
            "shop_id": shop_id,
            "items": [{"product_id": product_id, "qty": 2}],
            "payment_provider": "POS",
            "payment_method": "mill_card",
            "idempotency_key": "walkin-mc-disabled-001",
            "payment_meta": {
                "mill_card_count": 1,
            },
        },
    )

    assert response.status_code == 403, response.text
    assert "not enabled" in response.json()["detail"].lower()

    db = get_db()
    order = db.orders.find_one({
        "shop_id": shop_id,
        "idempotency_key": "walkin-mc-disabled-001",
    })
    assert order is None

def test_walkin_mill_card_rejects_invalid_card_counts():
    _, keeper_h, shop_id, product_id = _setup_walkin_mill_card_pos_test(
        "walkin-mill-card-invalid-count@dukani.dev"
    )

    invalid_counts = [0, -1, True, "1"]

    for index, card_count in enumerate(invalid_counts):
        response = client.post(
            "/api/orders/checkout",
            headers=keeper_h,
            json={
                "shop_id": shop_id,
                "items": [{"product_id": product_id, "qty": 2}],
                "payment_provider": "POS",
                "payment_method": "mill_card",
                "idempotency_key": f"walkin-mc-invalid-count-{index}",
                "payment_meta": {
                    "mill_card_count": card_count,
                },
            },
        )

        assert response.status_code == 400, (
            f"Expected rejection for card count {card_count!r}, "
            f"got {response.status_code}: {response.text}"
        )
        assert "valid positive number" in response.json()["detail"].lower()

def test_walkin_mill_card_requires_shortfall_payment_details():
    _, keeper_h, shop_id, product_id = _setup_walkin_mill_card_pos_test(
        "walkin-mill-card-shortfall-details@dukani.dev"
    )

    test_cases = [
        {
            "idempotency_key": "walkin-mc-missing-method-001",
            "payment_meta": {
                "mill_card_count": 1,
            },
            "expected_message": "choose cash or m-pesa",
        },
        {
            "idempotency_key": "walkin-mc-missing-phone-001",
            "payment_meta": {
                "mill_card_count": 1,
                "shortfall_method": "mpesa",
            },
            "expected_message": "phone number is required",
        },
        {
            "idempotency_key": "walkin-mc-missing-cash-001",
            "payment_meta": {
                "mill_card_count": 1,
                "shortfall_method": "cash",
            },
            "expected_message": "enter the cash received",
        },
        {
            "idempotency_key": "walkin-mc-insufficient-cash-001",
            "payment_meta": {
                "mill_card_count": 1,
                "shortfall_method": "cash",
                "cash_received": 19,
            },
            "expected_message": "cash received cannot be less",
        },
    ]

    for case in test_cases:
        response = client.post(
            "/api/orders/checkout",
            headers=keeper_h,
            json={
                "shop_id": shop_id,
                "items": [{"product_id": product_id, "qty": 8}],
                "payment_provider": "POS",
                "payment_method": "mill_card",
                "idempotency_key": case["idempotency_key"],
                "payment_meta": case["payment_meta"],
            },
        )

        assert response.status_code == 400, response.text
        assert case["expected_message"] in response.json()["detail"].lower()

def test_walkin_mill_card_idempotency_prevents_duplicate_redemption():
    _, keeper_h, shop_id, product_id = _setup_walkin_mill_card_pos_test(
        "walkin-mill-card-idempotency@dukani.dev"
    )

    payload = {
        "shop_id": shop_id,
        "items": [{"product_id": product_id, "qty": 2}],
        "payment_provider": "POS",
        "payment_method": "mill_card",
        "idempotency_key": "walkin-mc-idempotency-001",
        "payment_meta": {
            "mill_card_count": 1,
        },
    }

    first_response = client.post(
        "/api/orders/checkout",
        headers=keeper_h,
        json=payload,
    )
    assert first_response.status_code == 200, first_response.text

    second_response = client.post(
        "/api/orders/checkout",
        headers=keeper_h,
        json=payload,
    )
    assert second_response.status_code == 200, second_response.text

    first = first_response.json()
    second = second_response.json()

    assert first["order_id"] == second["order_id"]
    assert second["mill_card_redemption"]["card_count"] == 1

    db = get_db()
    saved_order = db.orders.find_one({"_id": first["order_id"]})

    assert saved_order is not None
    assert saved_order["payment_method"] == "mill_card"
    assert saved_order["mill_card_redemption"]["card_count"] == 1
    assert saved_order["total"] == 20
