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

def test_credit_legacy_owner_cross_shop_access():
    owner_a_headers = auth_headers("credit-owner-a@example.com", "owner")
    auth_headers("credit-owner-b@example.com", "owner")

    db = get_db()
    owner_a = db.users.find_one({"email": "credit-owner-a@example.com"})
    owner_b = db.users.find_one({"email": "credit-owner-b@example.com"})

    assert owner_a is not None
    assert owner_b is not None

    db.shops.insert_many([
        {
            "_id": "credit-shop-a",
            "owner_id": owner_a["_id"],
            "name": "Owner A Shop",
        },
        {
            "_id": "credit-shop-b",
            "owner_id": owner_b["_id"],
            "name": "Owner B Shop",
        },
    ])

    db.credit_customers.insert_one({
        "_id": "credit-ledger-b",
        "shop_id": "credit-shop-b",
        "name": "Owner B Customer",
        "phone": "0700000001",
        "balance": 500,
    })
    db.credit_customers.insert_one({
        "_id": "credit-ledger-a",
        "shop_id": "credit-shop-a",
        "name": "Owner A Customer",
        "phone": "0700000002",
        "balance": 200,
    })

    # An owner can list credit customers belonging to their own shop.
    own_shop_response = client.get(
        "/api/credit-customers?shop_id=credit-shop-a",
        headers=owner_a_headers,
    )
    assert own_shop_response.status_code == 200
    unfiltered_response = client.get(
        "/api/credit-customers",
        headers=owner_a_headers,
    )
    assert unfiltered_response.status_code == 200
    assert {item["_id"] for item in unfiltered_response.json()} == {
        "credit-ledger-a"
    }

    # An owner cannot list another owner's credit customers.
    foreign_list_response = client.get(
        "/api/credit-customers?shop_id=credit-shop-b",
        headers=owner_a_headers,
    )
    assert foreign_list_response.status_code == 403

    # An owner cannot create a credit customer in another owner's shop.
    foreign_create_response = client.post(
        "/api/credit-customers",
        headers=owner_a_headers,
        json={
            "name": "Unauthorized Customer",
            "phone": "0700000002",
            "shop_id": "credit-shop-b",
        },
    )
    assert foreign_create_response.status_code == 403

    # An owner cannot view another owner's customer payment history.
    foreign_history_response = client.get(
        "/api/credit-customers/credit-ledger-b/history",
        headers=owner_a_headers,
    )
    assert foreign_history_response.status_code == 403

    # An owner cannot make a manual payment against another owner's ledger.
    foreign_payment_response = client.post(
        "/api/credit-customers/credit-ledger-b/payment",
        headers=owner_a_headers,
        json={"amount": 100},
    )
    assert foreign_payment_response.status_code == 403

    # An owner cannot initiate an M-Pesa payment against another owner's ledger.
    foreign_stk_response = client.post(
        "/api/credit-customers/credit-ledger-b/payment-stk",
        headers=owner_a_headers,
        json={"amount": 100, "phone": "0700000001"},
    )
    assert foreign_stk_response.status_code == 403

    # Confirm the denied payment requests did not change the ledger balance.
    ledger_after = db.credit_customers.find_one({"_id": "credit-ledger-b"})
    assert ledger_after["balance"] == 500

    # Denied payment requests must not create payment-history records.
    history_count = db.credit_payments_history.count_documents({
        "ledger_id": "credit-ledger-b"
    })
    assert history_count == 0


def test_credit_legacy_shopkeeper_assignment_scope():
    owner_headers = auth_headers("credit-shop-owner@example.com", "owner")
    shopkeeper_headers = auth_headers(
        "credit-shopkeeper@example.com",
        "shopkeeper",
    )

    db = get_db()
    owner = db.users.find_one({"email": "credit-shop-owner@example.com"})
    shopkeeper = db.users.find_one({
        "email": "credit-shopkeeper@example.com"
    })

    assert owner is not None
    assert shopkeeper is not None

    db.shops.insert_many([
        {
            "_id": "credit-assigned-shop",
            "owner_id": owner["_id"],
            "name": "Assigned Shop",
        },
        {
            "_id": "credit-unassigned-shop",
            "owner_id": owner["_id"],
            "name": "Unassigned Shop",
        },
    ])

    db.assignments.insert_one({
        "shop_id": "credit-assigned-shop",
        "shopkeeper_id": shopkeeper["_id"],
        "owner_id": owner["_id"],
        "created_at": "test",
    })
    db.credit_customers.insert_many([
        {
            "_id": "credit-assigned-ledger",
            "shop_id": "credit-assigned-shop",
            "name": "Assigned Customer",
            "phone": "0700000003",
            "balance": 150,
        },
        {
            "_id": "credit-unassigned-ledger",
            "shop_id": "credit-unassigned-shop",
            "name": "Unassigned Customer",
            "phone": "0700000004",
            "balance": 250,
        },
    ])

    # The shopkeeper can access the shop assigned to them.
    assigned_response = client.get(
        "/api/credit-customers?shop_id=credit-assigned-shop",
        headers=shopkeeper_headers,
    )
    assert assigned_response.status_code == 200
    unfiltered_response = client.get(
        "/api/credit-customers",
        headers=shopkeeper_headers,
    )
    assert unfiltered_response.status_code == 200
    assert {item["_id"] for item in unfiltered_response.json()} == {
        "credit-assigned-ledger"
    }

    # The same shopkeeper cannot access a shop without an assignment.
    unassigned_response = client.get(
        "/api/credit-customers?shop_id=credit-unassigned-shop",
        headers=shopkeeper_headers,
    )
    assert unassigned_response.status_code == 403

# =========================================================
