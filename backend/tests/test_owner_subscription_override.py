from datetime import datetime, timedelta, timezone
import importlib

import mongomock
import pytest

owner_router = importlib.import_module("backend.routers.owner")


@pytest.fixture
def override_db(monkeypatch):
    client = mongomock.MongoClient()
    db = client["dukani_override_test"]
    monkeypatch.setattr(owner_router, "get_db", lambda: db)
    yield db
    client.close()


@pytest.mark.parametrize(
    ("plan", "expected_online"),
    [
        ("pos", False),
        ("pos_online", True),
    ],
)
def test_admin_override_grants_synchronized_30_day_subscription(
    override_db, plan, expected_online
):
    shop_id = "override-shop-001"
    admin = {"_id": "admin-001", "role": "admin"}

    override_db.shops.insert_one({
        "_id": shop_id,
        "owner_id": "owner-001",
        "subscription_status": "inactive",
    })

    result = owner_router.subscribe_shop(
        shop_id,
        {"plan": plan, "admin_override": True},
        admin,
    )

    shop = override_db.shops.find_one({"_id": shop_id})
    subscription = override_db.subscriptions.find_one(
        {"shop_id": shop_id}
    )

    assert result["activated"] is True
    assert result["admin_override"] is True
    assert result["plan"] == plan
    assert result["online_enabled"] is expected_online

    assert shop["subscription_plan"] == plan
    assert shop["subscription_status"] == "active"
    assert shop["pos_enabled"] is True
    assert shop["online_enabled"] is expected_online
    assert shop["is_online_enabled"] is expected_online

    assert subscription["plan"] == plan
    assert subscription["status"] == "active"
    assert subscription["is_paid"] is True

    start = datetime.fromisoformat(shop["subscription_start"])
    end = datetime.fromisoformat(shop["subscription_end"])
    sub_start = datetime.fromisoformat(subscription["subscription_start"])
    sub_end = datetime.fromisoformat(subscription["subscription_end"])

    assert start.tzinfo == timezone.utc
    assert end - start == timedelta(days=30)
    assert sub_start == start
    assert sub_end == end
    assert result["subscription_end"] == shop["subscription_end"]
