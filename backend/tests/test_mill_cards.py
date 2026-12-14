from datetime import datetime

import mongomock
import pytest
from fastapi import HTTPException

from backend.services.customer_accounts import (
    accept_mill_cards,
    accept_individual_mill_cards,
)


@pytest.fixture
def mill_card_db():
    client = mongomock.MongoClient()
    db = client["dukani_mill_cards_test"]
    db.mill_cards.create_index(
        [("serial_number", 1)],
        unique=True,
        name="unique_mill_card_serial_number",
    )
    yield db
    client.close()


def add_account(db, **overrides):
    account = {
        "_id": "account-001",
        "shop_id": "shop-001",
        "customer_name": "Test Worker",
        "balance": 20,
        "debt_balance": 20,
        "total_amount": 100,
        "amount_paid": 80,
        "customer_balance": 0,
        "mill_card_balance": 0,
    }
    account.update(overrides)
    db.credit_customers.insert_one(account)


def test_mill_cards_reduce_debt_first(mill_card_db):
    db = mill_card_db
    add_account(db)

    result = accept_mill_cards(
        db, "account-001", card_count=1, card_value=60, user_id="user-001"
    )

    account = db.credit_customers.find_one({"_id": "account-001"})

    assert result["total_value"] == 60
    assert result["debt_reduced"] == 20
    assert result["mill_card_credit_added"] == 40
    assert result["debt_balance"] == 0
    assert result["mill_card_balance"] == 40
    assert account["balance"] == 0
    assert account["amount_paid"] == 100
    assert account["status"] == "paid"


def test_multiple_cards_apply_configured_face_value(mill_card_db):
    db = mill_card_db
    add_account(db, debt_balance=100, balance=100, customer_balance=10)

    result = accept_mill_cards(
        db, "account-001", card_count=2, card_value=70
    )

    assert result["total_value"] == 140
    assert result["debt_reduced"] == 100
    assert result["mill_card_credit_added"] == 40
    assert result["debt_balance"] == 0
    assert result["mill_card_balance"] == 40
    account = db.credit_customers.find_one({"_id": "account-001"})
    assert account["customer_balance"] == 10


def test_mill_card_excess_does_not_change_customer_balance(mill_card_db):
    db = mill_card_db
    add_account(db, debt_balance=0, balance=0, customer_balance=25)

    result = accept_mill_cards(db, "account-001", card_count=1, card_value=60)

    account = db.credit_customers.find_one({"_id": "account-001"})
    assert result["mill_card_credit_added"] == 60
    assert account["mill_card_balance"] == 60
    assert account["customer_balance"] == 25


def test_mill_card_acceptance_records_one_transaction(mill_card_db):
    db = mill_card_db
    add_account(db)

    result = accept_mill_cards(
        db, "account-001", card_count=2, card_value=60, user_id="user-001"
    )

    transactions = list(db.customer_account_transactions.find({}))

    assert len(transactions) == 1
    transaction = transactions[0]
    assert transaction["type"] == "mill_card_acceptance"
    assert transaction["source"] == "mill_card"
    assert transaction["amount"] == 120
    assert transaction["created_by"] == "user-001"
    assert transaction["metadata"]["card_count"] == 2
    assert transaction["metadata"]["card_value"] == 60
    assert transaction["metadata"]["debt_reduced"] == result["debt_reduced"]


@pytest.mark.parametrize("card_count", [0, -1, 1.5, True, "2", None])
def test_invalid_mill_card_quantities_are_rejected(mill_card_db, card_count):
    db = mill_card_db
    add_account(db)

    with pytest.raises(HTTPException) as exc:
        accept_mill_cards(db, "account-001", card_count, 60)

    assert exc.value.status_code == 400
    assert db.customer_account_transactions.count_documents({}) == 0


@pytest.mark.parametrize("card_value", [0, -1, float("inf"), float("nan"), True, "invalid"])
def test_invalid_mill_card_values_are_rejected(mill_card_db, card_value):
    db = mill_card_db
    add_account(db)

    with pytest.raises(HTTPException) as exc:
        accept_mill_cards(db, "account-001", 1, card_value)

    assert exc.value.status_code == 400
    assert db.customer_account_transactions.count_documents({}) == 0


def test_missing_customer_account_is_rejected(mill_card_db):
    with pytest.raises(HTTPException) as exc:
        accept_mill_cards(mill_card_db, "missing-account", 1, 60)

    assert exc.value.status_code == 404
    assert mill_card_db.customer_account_transactions.count_documents({}) == 0


def test_individual_mill_cards_accept_multiple_cards(mill_card_db):
    db = mill_card_db
    add_account(db)

    cards = [
        {"serial_number": "mc001", "issue_date": "2026-12-10"},
        {"serial_number": "MC002", "issue_date": "2026-12-10"},
        {"serial_number": "MC003", "issue_date": "2026-12-11"},
    ]

    result = accept_individual_mill_cards(
        db,
        "account-001",
        cards,
        card_value=60,
        cash_payout=50,
        user_id="user-001",
    )

    saved_cards = list(
        db.mill_cards.find({}).sort("serial_number", 1)
    )

    assert result["card_count"] == 3
    assert result["total_value"] == 180
    assert result["debt_reduced"] == 20
    assert result["mill_card_credit_added"] == 160
    assert len(saved_cards) == 3
    assert [card["serial_number"] for card in saved_cards] == [
        "MC001", "MC002", "MC003"
    ]
    assert all(card["face_value"] == 60 for card in saved_cards)
    assert all(card["cash_payout"] == 50 for card in saved_cards)
    assert all(card["shop_id"] == "shop-001" for card in saved_cards)
    assert all(card["accepted_by"] == "user-001" for card in saved_cards)
    assert all(card["status"] == "collected" for card in saved_cards)
    assert saved_cards[0]["issue_date"] == "2026-12-10"
    assert saved_cards[2]["issue_date"] == "2026-12-11"

    accepted_at = datetime.fromisoformat(saved_cards[0]["accepted_at"])
    deadline = datetime.fromisoformat(saved_cards[0]["submission_deadline"])

    assert deadline.hour == 10
    assert deadline.minute == 0
    assert deadline.utcoffset().total_seconds() == 3 * 60 * 60
    assert deadline.date() > accepted_at.date()
    assert all(
        card["submission_deadline"] == saved_cards[0]["submission_deadline"]
        for card in saved_cards
    )


def test_same_customer_can_accept_more_cards_again_on_same_day(mill_card_db):
    db = mill_card_db
    add_account(db)

    first = accept_individual_mill_cards(
        db,
        "account-001",
        [{"serial_number": "MC100", "issue_date": "2026-12-12"}],
        card_value=60,
        cash_payout=50,
    )

    second = accept_individual_mill_cards(
        db,
        "account-001",
        [
            {"serial_number": "MC101", "issue_date": "2026-12-12"},
            {"serial_number": "MC102", "issue_date": "2026-12-12"},
        ],
        card_value=60,
        cash_payout=50,
    )

    assert first["card_count"] == 1
    assert second["card_count"] == 2
    assert db.mill_cards.count_documents({"account_id": "account-001"}) == 3


def test_duplicate_mill_card_serial_is_rejected(mill_card_db):
    db = mill_card_db
    add_account(db)

    card = [{"serial_number": "MC200", "issue_date": "2026-12-12"}]

    accept_individual_mill_cards(
        db, "account-001", card, card_value=60, cash_payout=50
    )

    with pytest.raises(HTTPException) as exc:
        accept_individual_mill_cards(
            db,
            "account-001",
            [{"serial_number": " mc200 ", "issue_date": "2026-12-12"}],
            card_value=60,
            cash_payout=50,
        )

    assert exc.value.status_code == 409
    assert db.mill_cards.count_documents({}) == 1
    assert db.customer_account_transactions.count_documents({}) == 1


def test_duplicate_serial_inside_same_submission_is_rejected(mill_card_db):
    db = mill_card_db
    add_account(db)

    cards = [
        {"serial_number": "MC300", "issue_date": "2026-12-12"},
        {"serial_number": "mc300", "issue_date": "2026-12-12"},
    ]

    with pytest.raises(HTTPException) as exc:
        accept_individual_mill_cards(
            db, "account-001", cards, card_value=60, cash_payout=50
        )

    assert exc.value.status_code == 409
    assert db.mill_cards.count_documents({}) == 0
    assert db.customer_account_transactions.count_documents({}) == 0


def test_invalid_individual_card_issue_date_is_rejected(mill_card_db):
    db = mill_card_db
    add_account(db)

    with pytest.raises(HTTPException) as exc:
        accept_individual_mill_cards(
            db,
            "account-001",
            [{"serial_number": "MC400", "issue_date": "not-a-date"}],
            card_value=60,
            cash_payout=50,
        )

    assert exc.value.status_code == 400
    assert db.mill_cards.count_documents({}) == 0
    assert db.customer_account_transactions.count_documents({}) == 0
