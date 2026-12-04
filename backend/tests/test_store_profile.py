import importlib

import mongomock
import pytest
from fastapi import HTTPException

owner_router = importlib.import_module("backend.routers.owner")
public_router = importlib.import_module("backend.routers.public")


@pytest.fixture
def test_db(monkeypatch):
    client = mongomock.MongoClient()
    db = client["store_profile_test"]
    monkeypatch.setattr(owner_router, "get_db", lambda: db)
    yield db
    client.close()


def test_owner_can_update_store_profile_and_normalize_whatsapp(test_db):
    shop_id = "shop-001"
    test_db.shops.insert_one({
        "_id": shop_id,
        "owner_id": "owner-001",
        "name": "Old Shop",
    })

    result = owner_router.update_store_profile(
        shop_id,
        {
            "name": "New Shop",
            "description": "A neighbourhood shop",
            "phone": "0712345678",
            "whatsapp_phone": "0712 345 678",
            "address": "Mombasa",
        },
        {"_id": "owner-001", "role": "owner"},
    )

    shop = test_db.shops.find_one({"_id": shop_id})

    assert result["shop"]["name"] == "New Shop"
    assert shop["description"] == "A neighbourhood shop"
    assert shop["phone"] == "0712345678"
    assert shop["whatsapp_phone"] == "+254712345678"
    assert shop["address"] == "Mombasa"
    assert "updated_at" in shop


def test_different_owner_cannot_update_store_profile(test_db):
    shop_id = "shop-002"
    test_db.shops.insert_one({
        "_id": shop_id,
        "owner_id": "owner-001",
        "name": "Owner Shop",
    })

    with pytest.raises(HTTPException) as exc:
        owner_router.update_store_profile(
            shop_id,
            {"name": "Changed Name"},
            {"_id": "owner-002", "role": "owner"},
        )

    assert exc.value.status_code == 403
    assert test_db.shops.find_one({"_id": shop_id})["name"] == "Owner Shop"


def test_admin_can_update_store_profile(test_db):
    shop_id = "shop-003"
    test_db.shops.insert_one({
        "_id": shop_id,
        "owner_id": "owner-001",
        "name": "Owner Shop",
    })

    result = owner_router.update_store_profile(
        shop_id,
        {"name": "Admin Updated Shop"},
        {"_id": "admin-001", "role": "admin"},
    )

    assert result["shop"]["name"] == "Admin Updated Shop"


@pytest.mark.parametrize(
    "number",
    [
        "call0712345678",
        "0712+345678",
        "++254712345678",
        "123",
    ],
)
def test_invalid_whatsapp_numbers_are_rejected(test_db, number):
    test_db.shops.insert_one({
        "_id": "shop-004",
        "owner_id": "owner-001",
        "name": "Test Shop",
    })

    with pytest.raises(HTTPException) as exc:
        owner_router.update_store_profile(
            "shop-004",
            {"whatsapp_phone": number},
            {"_id": "owner-001", "role": "owner"},
        )

    assert exc.value.status_code == 400


def test_public_shop_exposes_whatsapp_but_not_mpesa_secrets():
    shop = {
        "_id": "shop-005",
        "name": "Public Shop",
        "slug": "public-shop",
        "phone": "0712345678",
        "whatsapp_phone": "+254712345678",
        "mpesa_consumer_key": "secret-key",
        "mpesa_consumer_secret": "secret-value",
        "mpesa_passkey": "secret-passkey",
        "mpesa_shortcode": "123456",
    }

    result = public_router._public_shop_view(shop, "public-shop")

    assert result["whatsapp_phone"] == "+254712345678"
    assert result["mpesa_configured"] is True

    for field in (
        "mpesa_consumer_key",
        "mpesa_consumer_secret",
        "mpesa_passkey",
    ):
        assert field not in result

