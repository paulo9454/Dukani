import mongomock
import pytest
from fastapi import HTTPException

from backend.services.customer_accounts import apply_credit_sale_to_account


@pytest.fixture
def account_db():
    client = mongomock.MongoClient()
    db = client["dukani_customer_account_pos_test"]
    db.credit_customers.insert_one({
        "_id": "account-001",
        "shop_id": "shop-001",
        "customer_name": "Test Customer",
        "balance": 20,
        "debt_balance": 20,
        "customer_balance": 100,
        "mill_card_balance": 50,
    })
    yield db
    client.close()


def test_pos_credit_sale_uses_mill_card_then_customer_value_then_debt(account_db):
    result = apply_credit_sale_to_account(
        account_db,
        "account-001",
        300,
        "order-001",
        mill_cards_enabled=True,
    )

    account = account_db.credit_customers.find_one({"_id": "account-001"})

    assert result["mill_card_balance_used"] == 50
    assert result["customer_balance_used"] == 100
    assert result["debt_added"] == 150
    assert account["mill_card_balance"] == 0
    assert account["customer_balance"] == 0
    assert account["debt_balance"] == 170
    assert account_db.customer_account_transactions.count_documents({}) == 1


def test_pos_credit_sale_does_not_use_mill_cards_when_disabled(account_db):
    result = apply_credit_sale_to_account(
        account_db,
        "account-001",
        300,
        "order-disabled",
        mill_cards_enabled=False,
    )

    account = account_db.credit_customers.find_one({"_id": "account-001"})

    assert result["mill_card_balance_used"] == 0
    assert result["customer_balance_used"] == 100
    assert result["debt_added"] == 200
    assert account["mill_card_balance"] == 50
    assert account["customer_balance"] == 0
    assert account["debt_balance"] == 220


def test_repeated_pos_credit_sale_does_not_deduct_twice(account_db):
    first = apply_credit_sale_to_account(
        account_db,
        "account-001",
        300,
        "order-002",
        mill_cards_enabled=True,
    )
    second = apply_credit_sale_to_account(
        account_db,
        "account-001",
        300,
        "order-002",
        mill_cards_enabled=True,
    )

    account = account_db.credit_customers.find_one({"_id": "account-001"})

    assert second == first
    assert account["mill_card_balance"] == 0
    assert account["customer_balance"] == 0
    assert account["debt_balance"] == 170
    assert account_db.customer_account_transactions.count_documents({
        "type": "pos_credit_sale",
        "metadata.order_id": "order-002",
    }) == 1


def test_pos_credit_sale_rejects_reused_order_with_different_amount(account_db):
    apply_credit_sale_to_account(
        account_db,
        "account-001",
        300,
        "order-003",
        mill_cards_enabled=True,
    )

    with pytest.raises(HTTPException) as exc:
        apply_credit_sale_to_account(
            account_db,
            "account-001",
            301,
            "order-003",
            mill_cards_enabled=True,
        )

    assert exc.value.status_code == 409
    account = account_db.credit_customers.find_one({"_id": "account-001"})
    assert account["debt_balance"] == 170
    assert account_db.customer_account_transactions.count_documents({
        "metadata.order_id": "order-003",
    }) == 1
