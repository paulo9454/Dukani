from fastapi.testclient import TestClient

from backend.server import app
from backend.db.mongo import reset_db, get_db
from backend.middleware.rate_limit import reset_rate_limits


client = TestClient(app)


def setup_function():
    reset_db()
    reset_rate_limits()


def create_test_shop_and_products():
    device_id = "online-reservation-test-device"

    register = client.post("/api/auth/register", json={
        "email": "online-reservation-test@example.com",
        "password": "Passw0rd!",
        "full_name": "Online Reservation Test",
        "role": "owner",
        "device_id": device_id,
    })
    assert register.status_code == 200, register.text

    headers = {
        "Authorization": f"Bearer {register.json()['access_token']}"
    }

    shop_response = client.post(
        "/api/owner/shops",
        headers=headers,
        json={
            "name": "Online Reservation Test Shop",
            "device_id": device_id,
        },
    )
    assert shop_response.status_code == 200, shop_response.text
    shop = shop_response.json()["shop"]

    def create_product(name, stock):
        response = client.post("/api/products", headers=headers, data={
            "shop_id": shop["_id"],
            "name": name,
            "price": "100",
            "stock": str(stock),
            "product_type": "standard",
            "description": "Online reservation regression test",
        })
        assert response.status_code == 200, response.text
        return response.json()

    first = create_product("Reservation Product A", 5)
    second = create_product("Reservation Product B", 1)

    return shop, first, second


def test_successful_guest_order_reserves_stock():
    shop, first, _ = create_test_shop_and_products()
    db = get_db()

    response = client.post("/api/orders/create", json={
        "shop_slug": shop["slug"],
        "payment_method": "cash",
        "items": [{
            "product_id": first["_id"],
            "quantity": 2,
        }],
        "customer_info": {
            "name": "Guest Buyer",
            "phone": "0700000201",
        },
    })

    assert response.status_code == 200, response.text

    product = db.products.find_one({"_id": first["_id"]})
    order = db.orders.find_one({"_id": response.json()["order_id"]})

    assert product["stock"] == 3
    assert product.get("reserved", 0) == 2
    assert order is not None
    assert order["payment_status"] == "pending"
    assert order["payment_method"] == "cash"
    assert order["payment_provider"] == "cash"


def test_failed_guest_order_rolls_back_earlier_reservation():
    shop, first, second = create_test_shop_and_products()
    db = get_db()

    response = client.post("/api/orders/create", json={
        "shop_slug": shop["slug"],
        "payment_method": "cash",
        "items": [
            {
                "product_id": first["_id"],
                "quantity": 1,
            },
            {
                "product_id": second["_id"],
                "quantity": 2,
            },
        ],
        "customer_info": {
            "name": "Guest Buyer",
            "phone": "0700000202",
        },
    })

    assert response.status_code == 400, response.text

    first_after = db.products.find_one({"_id": first["_id"]})
    second_after = db.products.find_one({"_id": second["_id"]})

    assert first_after["stock"] == 5
    assert first_after.get("reserved", 0) == 0

    assert second_after["stock"] == 1
    assert second_after.get("reserved", 0) == 0

    assert db.orders.count_documents({
        "shop_id": shop["_id"],
        "customer_info.phone": "0700000202",
    }) == 0


def test_unconfigured_mpesa_checkout_is_rejected():
    shop, first, _ = create_test_shop_and_products()
    db = get_db()

    response = client.post("/api/orders/create", json={
        "shop_slug": shop["slug"],
        "payment_method": "mpesa",
        "items": [{
            "product_id": first["_id"],
            "quantity": 2,
        }],
        "customer_info": {
            "name": "M-Pesa Guest",
            "phone": "0700000203",
        },
    })

    assert response.status_code == 400
    assert "M-Pesa is not configured" in response.json()["detail"]

    product = db.products.find_one({"_id": first["_id"]})
    assert product["stock"] == 5
    assert product.get("reserved", 0) == 0

    assert db.orders.count_documents({
        "shop_id": shop["_id"],
        "customer_info.phone": "0700000203",
    }) == 0

def test_stale_checkout_total_rejects_order_and_rolls_back_stock():
    shop, first, _ = create_test_shop_and_products()
    db = get_db()

    response = client.post("/api/orders/create", json={
        "shop_slug": shop["slug"],
        "payment_method": "cash",
        "expected_total": 90,
        "items": [{
            "product_id": first["_id"],
            "quantity": 1,
        }],
        "customer_info": {
            "name": "Stale Price Buyer",
            "phone": "0700000204",
        },
    })

    assert response.status_code == 409, response.text

    detail = response.json()["detail"]
    assert detail["code"] == "PRICE_CHANGED"
    assert detail["expected_total"] == 90
    assert detail["current_total"] == 100

    product = db.products.find_one({"_id": first["_id"]})
    assert product["stock"] == 5
    assert product.get("reserved", 0) == 0

    assert db.orders.count_documents({
        "shop_id": shop["_id"],
        "customer_info.phone": "0700000204",
    }) == 0
