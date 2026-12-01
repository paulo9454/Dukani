import importlib

import mongomock
import pytest


payments_router = importlib.import_module("backend.routers.payments")


@pytest.fixture
def callback_db(monkeypatch):
    client = mongomock.MongoClient()
    db = client["dukani_mpesa_callback_test"]

    # mongomock 4.1.2 does not support aggregation-pipeline updates.
    # Simulate this one production operation for callback unit tests only.
    original_find_one_and_update = db.credit_customers.find_one_and_update

    def compatible_find_one_and_update(query, update, **kwargs):
        if not isinstance(update, list):
            return original_find_one_and_update(query, update, **kwargs)

        ledger = db.credit_customers.find_one(query)
        if not ledger:
            return None

        reference = query["mpesa_payment_references"]["$ne"]
        payment = db.payments.find_one({"reference": reference})
        amount = float((payment or {}).get("amount") or 0)

        total = float(ledger.get("total_amount", ledger.get("balance", 0)) or 0)
        paid = float(ledger.get("amount_paid", 0) or 0) + amount
        balance = max(total - paid, 0)

        db.credit_customers.update_one(
            {"_id": ledger["_id"]},
            {
                "$set": {
                    "amount_paid": paid,
                    "balance": balance,
                    "status": "paid" if balance <= 0 else "open",
                    "updated_at": payments_router._now_iso(),
                },
                "$addToSet": {"mpesa_payment_references": reference},
            },
        )
        return db.credit_customers.find_one({"_id": ledger["_id"]})

    monkeypatch.setattr(
        db.credit_customers,
        "find_one_and_update",
        compatible_find_one_and_update,
    )

    order_updates = []

    monkeypatch.setattr(payments_router, "get_db", lambda: db)
    monkeypatch.setattr(
        payments_router,
        "_mark_order_payment",
        lambda *args: order_updates.append(args),
    )

    yield db, order_updates
    client.close()


def add_credit_payment(db, reference="mpesa-test-001"):
    db.credit_customers.insert_one({
        "_id": "credit-001",
        "shop_id": "shop-001",
        "total_amount": 500.0,
        "amount_paid": 0.0,
        "balance": 500.0,
        "status": "open",
    })

    db.payments.insert_one({
        "_id": "payment-001",
        "reference": reference,
        "provider": "mpesa",
        "status": "pending",
        "amount": 200.0,
        "currency": "KES",
        "shop_id": "shop-001",
        "credit_id": "credit-001",
        "credit_ledger_id": "credit-001",
        "payment_type": "credit_settlement",
    })


def callback(reference, result_code=0):
    return {
        "Body": {
            "stkCallback": {
                "CheckoutRequestID": reference,
                "ResultCode": result_code,
                "ResultDesc": "Success" if result_code == 0 else "Failed",
            }
        }
    }


def test_successful_credit_callback_updates_balance_and_history(callback_db):
    db, _ = callback_db
    add_credit_payment(db)

    payments_router.mpesa_callback(callback("mpesa-test-001"))

    credit = db.credit_customers.find_one({"_id": "credit-001"})
    history = list(db.credit_payments_history.find({
        "reference": "mpesa-test-001"
    }))

    assert credit["balance"] == 300.0
    assert credit["amount_paid"] == 200.0
    assert len(history) == 1
    assert history[0]["method"] == "mpesa"


def test_duplicate_success_callback_does_not_deduct_twice(callback_db):
    db, _ = callback_db
    add_credit_payment(db)

    payments_router.mpesa_callback(callback("mpesa-test-001"))
    payments_router.mpesa_callback(callback("mpesa-test-001"))

    credit = db.credit_customers.find_one({"_id": "credit-001"})
    history_count = db.credit_payments_history.count_documents({
        "reference": "mpesa-test-001"
    })

    assert credit["balance"] == 300.0
    assert credit["amount_paid"] == 200.0
    assert history_count == 1


def test_unknown_reference_does_not_create_payment(callback_db):
    db, _ = callback_db

    payments_router.mpesa_callback(callback("unknown-reference"))

    assert db.payments.count_documents({
        "reference": "unknown-reference"
    }) == 0


def test_late_failure_does_not_reverse_success(callback_db):
    db, _ = callback_db
    add_credit_payment(db)

    payments_router.mpesa_callback(callback("mpesa-test-001", 0))
    payments_router.mpesa_callback(callback("mpesa-test-001", 1))

    payment = db.payments.find_one({"reference": "mpesa-test-001"})
    credit = db.credit_customers.find_one({"_id": "credit-001"})

    assert payment["status"] == "success"
    assert credit["balance"] == 300.0
    assert db.credit_payments_history.count_documents({
        "reference": "mpesa-test-001"
    }) == 1
