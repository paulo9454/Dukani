import asyncio
import importlib
import json
from fastapi import HTTPException
import hmac
import hashlib

import mongomock
import pytest
from starlette.requests import Request


payments_router = importlib.import_module("backend.routers.payments")

TEST_SECRET = "paystack-webhook-test-secret"


@pytest.fixture
def webhook_db(monkeypatch):
    client = mongomock.MongoClient()
    db = client["dukani_paystack_webhook_test"]

    monkeypatch.setattr(payments_router, "get_db", lambda: db)
    monkeypatch.setattr(
        payments_router, "_mark_order_payment", lambda *args: None
    )
    monkeypatch.setenv("PAYSTACK_SECRET_KEY", TEST_SECRET)

    yield db
    client.close()


def make_request(payload):
    body = json.dumps(payload).encode()
    signature = hmac.new(
        TEST_SECRET.encode(),
        body,
        hashlib.sha512,
    ).hexdigest()

    sent = False

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {
                "type": "http.request",
                "body": body,
                "more_body": False,
            }
        return {"type": "http.disconnect"}

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/paystack/webhook",
        "raw_path": b"/paystack/webhook",
        "query_string": b"",
        "headers": [
            (b"x-paystack-signature", signature.encode()),
        ],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }

    return Request(scope, receive)

def add_pending_payment(db, reference="paystack-test-001"):
    db.shops.insert_one({
        "_id": "shop-001",
        "subscription_plan": "pos",
        "subscription_status": "expired",
    })

    db.payments.insert_one({
        "reference": reference,
        "provider": "paystack",
        "status": "pending",
        "amount": 1000,
        "currency": "KES",
        "shop_id": "shop-001",
        "subscription_plan": "pos",
        "payment_type": "subscription",
    })


def success_payload(reference="paystack-test-001", amount=100000, currency="KES"):
    return {
        "event": "charge.success",
        "data": {
            "reference": reference,
            "status": "success",
            "amount": amount,
            "currency": currency,
        },
    }



async def call_webhook(request):
    body = await request.body()
    signature = hmac.new(
        TEST_SECRET.encode(),
        body,
        hashlib.sha512,
    ).hexdigest()

    return await payments_router.paystack_webhook(
        request,
        signature,
    )

def test_successful_webhook_activates_subscription(webhook_db):
    add_pending_payment(webhook_db)

    response = asyncio.run(
        call_webhook(
            make_request(success_payload())
        )
    )

    payment = webhook_db.payments.find_one(
        {"reference": "paystack-test-001"}
    )
    subscription = webhook_db.subscriptions.find_one(
        {"shop_id": "shop-001"}
    )

    assert response["ok"] is True
    assert payment["status"] == "success"
    assert payment.get("subscription_activated_at")
    assert subscription["status"] == "active"
    assert subscription["is_paid"] is True


def test_duplicate_success_webhook_does_not_extend_twice(webhook_db):
    add_pending_payment(webhook_db)

    request_payload = success_payload()

    asyncio.run(
        call_webhook(make_request(request_payload))
    )
    first_expiry = webhook_db.subscriptions.find_one(
        {"shop_id": "shop-001"}
    )["subscription_end"]

    response = asyncio.run(
        call_webhook(make_request(request_payload))
    )
    second_expiry = webhook_db.subscriptions.find_one(
        {"shop_id": "shop-001"}
    )["subscription_end"]

    assert first_expiry == second_expiry
    assert response["idempotent"] is True


def test_failed_webhook_does_not_activate_subscription(webhook_db):
    add_pending_payment(webhook_db)

    response = asyncio.run(
        call_webhook(
            make_request({
                "event": "charge.failed",
                "data": {"reference": "paystack-test-001"},
            })
        )
    )

    payment = webhook_db.payments.find_one(
        {"reference": "paystack-test-001"}
    )

    assert response["subscription_activated"] is False
    assert payment["status"] == "failed"
    assert webhook_db.subscriptions.count_documents(
        {"shop_id": "shop-001"}
    ) == 0


def test_amount_currency_mismatch_is_not_accepted(webhook_db):
    add_pending_payment(webhook_db)

    response = asyncio.run(
        call_webhook(
            make_request(
                success_payload(amount=90000, currency="USD")
            )
        )
    )

    payment = webhook_db.payments.find_one(
        {"reference": "paystack-test-001"}
    )

    assert response["ignored"] == "amount_currency_mismatch"
    assert payment["status"] == "pending"
    assert webhook_db.subscriptions.count_documents(
        {"shop_id": "shop-001"}
    ) == 0

def test_missing_secret_rejects_webhook(webhook_db, monkeypatch):
    monkeypatch.delenv("PAYSTACK_SECRET_KEY", raising=False)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            payments_router.paystack_webhook(
                make_request(success_payload())
            )
        )

    assert exc.value.status_code == 503
