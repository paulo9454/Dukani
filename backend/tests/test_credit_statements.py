from datetime import date, datetime, timezone

import mongomock
import pytest
from fastapi.testclient import TestClient

from backend.server import app
from backend.core.security import create_access_token
from backend.core import deps
from backend.routers import credit_statements, notifications
from backend.tasks import credit_statement_reminders


@pytest.fixture
def credit_statement_api(monkeypatch):
    mongo = mongomock.MongoClient()
    db = mongo["dukani_credit_statement_test"]
    monkeypatch.setattr(deps, "get_db", lambda: db)
    monkeypatch.setattr(credit_statements, "get_db", lambda: db)
    monkeypatch.setattr(notifications, "get_db", lambda: db)
    monkeypatch.setattr(credit_statement_reminders, "get_db", lambda: db)
    client = TestClient(app)

    def headers(user_id, role="owner"):
        db.users.insert_one({"_id": user_id, "role": role, "is_active": True})
        return {"Authorization": f"Bearer {create_access_token(user_id, role)}"}

    yield db, client, headers
    client.close()
    mongo.close()


def test_statement_uses_current_balance_and_whatsapp_link(credit_statement_api):
    db, client, headers = credit_statement_api
    auth = headers("owner-a")
    db.shops.insert_one({"_id": "shop-a", "owner_id": "owner-a", "name": "Rose Shop"})
    db.credit_customers.insert_one({
        "_id": "credit-a", "shop_id": "shop-a", "customer_name": "Amina",
        "phone": "0712345678", "total_amount": 900, "amount_paid": 250, "balance": 650,
    })
    db.credit_payments_history.insert_one({
        "_id": "payment-a", "credit_id": "credit-a", "shop_id": "shop-a",
        "amount": 250, "type": "credit_payment", "created_at": "2026-12-01T10:00:00+00:00",
    })

    response = client.get("/api/credit-statements/credit-a", headers=auth)
    assert response.status_code == 200
    data = response.json()
    assert data["balance"] == 650
    assert data["customer_name"] == "Amina"
    assert data["shop_name"] == "Rose Shop"
    assert "KES 650.00" in data["message"]
    assert data["whatsapp_url"].startswith("https://wa.me/254712345678?text=")
    assert len(data["transactions"]) == 1


def test_owner_cannot_read_another_shop_statement(credit_statement_api):
    db, client, headers = credit_statement_api
    auth = headers("owner-a")
    db.shops.insert_one({"_id": "shop-b", "owner_id": "owner-b"})
    db.credit_customers.insert_one({"_id": "credit-b", "shop_id": "shop-b", "balance": 400})

    response = client.get("/api/credit-statements/credit-b", headers=auth)
    assert response.status_code == 403


def test_reminders_are_opt_in_and_created_once_per_fourteen_days(credit_statement_api):
    db, client, headers = credit_statement_api
    auth = headers("owner-a")
    db.shops.insert_one({
        "_id": "shop-a", "owner_id": "owner-a",
        "credit_reminders_enabled": True, "name": "Rose Shop",
    })
    db.credit_customers.insert_one({
        "_id": "credit-a", "shop_id": "shop-a", "customer_name": "Amina", "balance": 500,
    })

    first = credit_statement_reminders.run_credit_statement_reminders(today=date(2026, 12, 27))
    second = credit_statement_reminders.run_credit_statement_reminders(today=date(2026, 12, 28))
    assert first == {"created": 1, "skipped": 0}
    assert second == {"created": 0, "skipped": 0}
    assert db.notifications.count_documents({"type": "CREDIT_STATEMENT_DUE"}) == 1

    notices = client.get("/api/notifications", headers=auth)
    assert notices.status_code == 200
    assert any(n["type"] == "CREDIT_STATEMENT_DUE" for n in notices.json())


def test_reminder_setting_is_shop_owner_scoped(credit_statement_api):
    db, client, headers = credit_statement_api
    auth = headers("owner-a")
    db.shops.insert_one({"_id": "shop-b", "owner_id": "owner-b"})

    response = client.put(
        "/api/credit-statements/shop/shop-b/settings",
        headers=auth,
        json={"enabled": True},
    )
    assert response.status_code == 403
    assert db.shops.find_one({"_id": "shop-b"}).get("credit_reminders_enabled") is None
