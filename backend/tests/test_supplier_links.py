import uuid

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


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_supplier_can_be_linked_listed_and_not_duplicated(
    client, owner_token
):
    db = get_db()
    shop = db.shops.find_one({"slug": "seed-main-shop"})
    assert shop is not None

    supplier_id = str(uuid.uuid4())
    db.suppliers.insert_one({
        "_id": supplier_id,
        "name": "Supplier Link Test",
        "owner_id": shop["owner_id"],
        "contact": "0700000000",
        "product_ids": [],
        "history": [],
    })

    headers = auth(owner_token)
    try:
        first = client.post(
            "/api/inventory/link-supplier",
            headers=headers,
            json={"shop_id": shop["_id"], "supplier_id": supplier_id},
        )
        assert first.status_code == 200, first.text
        assert first.json()["message"] == "Supplier linked successfully"

        second = client.post(
            "/api/inventory/link-supplier",
            headers=headers,
            json={"shop_id": shop["_id"], "supplier_id": supplier_id},
        )
        assert second.status_code == 200, second.text
        assert second.json()["message"] == "Supplier already linked"

        assert db.shop_suppliers.count_documents({
            "shop_id": shop["_id"],
            "supplier_id": supplier_id,
        }) == 1

        listing = client.get(
            f"/api/inventory/shop/{shop['_id']}/suppliers",
            headers=headers,
        )
        assert listing.status_code == 200, listing.text
        assert any(item["_id"] == supplier_id for item in listing.json())
    finally:
        db.shop_suppliers.delete_many({"supplier_id": supplier_id})
        db.suppliers.delete_one({"_id": supplier_id})


def test_supplier_owned_by_another_user_cannot_be_linked(
    client, owner_token
):
    db = get_db()
    shop = db.shops.find_one({"slug": "seed-main-shop"})
    assert shop is not None

    supplier_id = str(uuid.uuid4())
    db.suppliers.insert_one({
        "_id": supplier_id,
        "name": "Foreign Supplier Test",
        "owner_id": "different-owner-id",
        "product_ids": [],
        "history": [],
    })

    try:
        response = client.post(
            "/api/inventory/link-supplier",
            headers=auth(owner_token),
            json={"shop_id": shop["_id"], "supplier_id": supplier_id},
        )
        assert response.status_code == 404, response.text
        assert db.shop_suppliers.count_documents({
            "shop_id": shop["_id"],
            "supplier_id": supplier_id,
        }) == 0
    finally:
        db.suppliers.delete_one({"_id": supplier_id})
from backend.core.security import create_access_token


def create_other_owner(db):
    user_id = str(uuid.uuid4())
    db.users.insert_one({
        "_id": user_id,
        "email": f"{user_id}@test.local",
        "role": "owner",
        "is_active": True,
    })
    return user_id, auth(create_access_token(user_id, "owner"))


def test_other_owner_cannot_link_supplier_to_foreign_shop(client, owner_token):
    db = get_db()
    shop = db.shops.find_one({"slug": "seed-main-shop"})
    assert shop is not None

    supplier_id = str(uuid.uuid4())
    db.suppliers.insert_one({
        "_id": supplier_id,
        "name": "Foreign Shop Supplier Test",
        "owner_id": shop["owner_id"],
        "product_ids": [],
        "history": [],
    })

    other_owner_id, headers = create_other_owner(db)

    try:
        response = client.post(
            "/api/inventory/link-supplier",
            headers=headers,
            json={"shop_id": shop["_id"], "supplier_id": supplier_id},
        )
        assert response.status_code == 403, response.text

        assert db.shop_suppliers.count_documents({
            "shop_id": shop["_id"],
            "supplier_id": supplier_id,
        }) == 0
    finally:
        db.suppliers.delete_one({"_id": supplier_id})
        db.users.delete_one({"_id": other_owner_id})


def test_other_owner_cannot_list_foreign_shop_suppliers(client, owner_token):
    db = get_db()
    shop = db.shops.find_one({"slug": "seed-main-shop"})
    assert shop is not None

    other_owner_id, headers = create_other_owner(db)

    try:
        response = client.get(
            f"/api/inventory/shop/{shop['_id']}/suppliers",
            headers=headers,
        )
        assert response.status_code == 403, response.text
    finally:
        db.users.delete_one({"_id": other_owner_id})
