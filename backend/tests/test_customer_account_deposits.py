import mongomock
import pytest
from fastapi import HTTPException

from backend.services.customer_accounts import add_customer_value


@pytest.fixture
def account_db():
    client = mongomock.MongoClient()
    db = client["dukani_customer_account_deposits_test"]
    db.credit_customers.insert_one({
        "_id": "account-001",
        "shop_id": "shop-001",
        "customer_name": "Test Customer",
        "balance": 20,
        "debt_balance": 20,
        "customer_balance": 100,
    })
    yield db
    client.close()


@pytest.mark.parametrize(
    ("source", "field"),
    [
        ("cash_deposit", "customer_balance"),
        ("mpesa_deposit", "customer_balance"),
        ("adjustment", "customer_balance"),
    ],
)
def test_deposit_updates_correct_balance_and_creates_ledger(
    account_db, source, field
):
    tx = add_customer_value(
        account_db,
        "account-001",
        amount=75,
        source=source,
        user_id="user-001",
    )

    account = account_db.credit_customers.find_one({"_id": "account-001"})

    assert account[field] == 175
    assert tx["type"] == source
    assert tx["source"] == source
    assert tx["amount"] == 75
    assert tx["created_by"] == "user-001"
    assert account_db.customer_account_transactions.count_documents({
        "account_id": "account-001",
        "type": source,
    }) == 1


def test_legacy_voucher_deposit_source_is_rejected(account_db):
    with pytest.raises(HTTPException) as exc:
        add_customer_value(
            account_db,
            "account-001",
            amount=120,
            source="voucher_deposit",
        )

    assert exc.value.status_code == 400
    account = account_db.credit_customers.find_one({"_id": "account-001"})
    assert account["customer_balance"] == 100
    assert account_db.customer_account_transactions.count_documents({}) == 0


@pytest.mark.parametrize(
    ("amount", "source", "status_code"),
    [
        (0, "cash_deposit", 400),
        (-10, "cash_deposit", 400),
        (50, "unknown_source", 400),
        (50, "voucher_deposit", 400),
    ],
)
def test_invalid_deposit_is_rejected_without_changes(
    account_db, amount, source, status_code
):
    with pytest.raises(HTTPException) as exc:
        add_customer_value(
            account_db,
            "account-001",
            amount=amount,
            source=source,
        )

    assert exc.value.status_code == status_code
    account = account_db.credit_customers.find_one({"_id": "account-001"})
    assert account["customer_balance"] == 100
    assert account_db.customer_account_transactions.count_documents({}) == 0


def test_deposit_rejects_missing_account(account_db):
    with pytest.raises(HTTPException) as exc:
        add_customer_value(
            account_db,
            "missing-account",
            amount=50,
            source="cash_deposit",
        )

    assert exc.value.status_code == 404
    assert account_db.customer_account_transactions.count_documents({}) == 0
