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
    assert register.status_code == 200, register.text
    token = register.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}

def setup_function():
    reset_db()
    reset_rate_limits()

def test_partner_assignment_is_limited_to_own_shops():
    partner_h = auth_headers("partner11@dukani.dev", "partner")
    owner_h = auth_headers("owner11@dukani.dev", "owner")
    auth_headers("keeper11@dukani.dev", "shopkeeper")

    partner_shop = client.post(
        "/api/owner/shops",
        headers=partner_h,
        json={"name": "Partner Own Shop"},
    )
    assert partner_shop.status_code == 200, partner_shop.text
    partner_shop_id = partner_shop.json()["shop"]["_id"]

    owner_shop = client.post(
        "/api/owner/shops",
        headers=owner_h,
        json={
            "name": "Another Owner Shop",
            "device_id": "test-device-owner11@dukani.dev",
        },
    )
    assert owner_shop.status_code == 200, owner_shop.text
    owner_shop_id = owner_shop.json()["shop"]["_id"]

    db = get_db()
    keeper_id = db.users.find_one(
        {"email": "keeper11@dukani.dev"}
    )["_id"]

    own_assignment = client.post(
        f"/api/owner/shops/{partner_shop_id}/shopkeepers/{keeper_id}",
        headers=partner_h,
    )
    assert own_assignment.status_code == 200, own_assignment.text

    own_view = client.get(
        f"/api/owner/shops/{partner_shop_id}/assignments",
        headers=partner_h,
    )
    assert own_view.status_code == 200, own_view.text
    assert keeper_id in {
        item["shopkeeper_id"]
        for item in own_view.json()["assignments"]
    }

    foreign_assignment = client.post(
        f"/api/owner/shops/{owner_shop_id}/shopkeepers/{keeper_id}",
        headers=partner_h,
    )
    assert foreign_assignment.status_code == 403, foreign_assignment.text

    foreign_view = client.get(
        f"/api/owner/shops/{owner_shop_id}/assignments",
        headers=partner_h,
    )
    assert foreign_view.status_code == 403, foreign_view.text
