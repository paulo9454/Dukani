import httpx
import mongomock
import pytest

from fastapi import HTTPException
from backend.routers import payments as payments_router


@pytest.fixture
def verify_db(monkeypatch):
    client = mongomock.MongoClient()
    db = client["dukani_paystack_verify_test"]

    monkeypatch.setattr(payments_router, "get_db", lambda: db)
    monkeypatch.setattr(payments_router, "_mark_order_payment", lambda *args: None)
    monkeypatch.setattr(payments_router, "_paystack_live", lambda: True)
    monkeypatch.setenv("PAYSTACK_SECRET_KEY", "test-secret")

    db.payments.insert_one({
        "reference": "verify-test-001",
        "provider": "paystack",
        "status": "pending",
        "amount": 1000,
        "currency": "KES",
        "payment_type": "order",
    })

    yield db
    client.close()


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


def provider_response(status, amount=100000, currency="KES"):
    return FakeResponse({
        "status": True,
        "data": {
            "status": status,
            "reference": "verify-test-001",
            "amount": amount,
            "currency": currency,
        },
    })


def verify(reference="verify-test-001"):
    return payments_router.paystack_verify(
        reference=reference,
        payload=None,
        user=None,
    )


def test_network_timeout_keeps_payment_pending(verify_db, monkeypatch):
    def timeout(*args, **kwargs):
        raise httpx.TimeoutException("Paystack timeout")

    monkeypatch.setattr(payments_router.httpx, "get", timeout)

    with pytest.raises(HTTPException) as exc:
        verify()

    assert exc.value.status_code == 502
    payment = verify_db.payments.find_one({"reference": "verify-test-001"})
    assert payment["status"] == "pending"


def test_pending_provider_transaction_keeps_payment_pending(
    verify_db, monkeypatch
):
    monkeypatch.setattr(
        payments_router.httpx,
        "get",
        lambda *args, **kwargs: provider_response("pending"),
    )

    with pytest.raises(HTTPException) as exc:
        verify()

    assert exc.value.status_code == 409
    payment = verify_db.payments.find_one({"reference": "verify-test-001"})
    assert payment["status"] == "pending"


def test_confirmed_success_marks_payment_successful(
    verify_db, monkeypatch
):
    monkeypatch.setattr(
        payments_router.httpx,
        "get",
        lambda *args, **kwargs: provider_response("success"),
    )

    result = verify()

    payment = verify_db.payments.find_one({"reference": "verify-test-001"})

    assert result["verified"] is True
    assert result["status"] == "success"
    assert payment["status"] == "success"


def test_confirmed_failure_marks_payment_failed(
    verify_db, monkeypatch
):
    monkeypatch.setattr(
        payments_router.httpx,
        "get",
        lambda *args, **kwargs: provider_response("failed"),
    )

    result = verify()

    payment = verify_db.payments.find_one({"reference": "verify-test-001"})

    assert result["verified"] is False
    assert result["status"] == "failed"
    assert payment["status"] == "failed"


@pytest.mark.parametrize(
    "amount,currency",
    [
        (90000, "KES"),
        (100000, "USD"),
    ],
)
def test_amount_or_currency_mismatch_keeps_payment_pending(
    verify_db, monkeypatch, amount, currency
):
    monkeypatch.setattr(
        payments_router.httpx,
        "get",
        lambda *args, **kwargs: provider_response(
            "success",
            amount=amount,
            currency=currency,
        ),
    )

    with pytest.raises(HTTPException) as exc:
        verify()

    assert exc.value.status_code == 409
    payment = verify_db.payments.find_one({"reference": "verify-test-001"})
    assert payment["status"] == "pending"
