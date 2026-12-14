from datetime import datetime, timezone, timedelta, time
from contextlib import nullcontext
import os
import uuid

from fastapi import HTTPException


VALUE_SOURCES = {"cash_deposit", "mpesa_deposit", "adjustment"}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()

def mill_card_submission_deadline(accepted_at=None):
    """
    Return 10:00 AM Kenya time on the day after the card is accepted.
    """
    kenya_tz = timezone(timedelta(hours=3))

    if accepted_at is None:
        accepted_at = datetime.now(timezone.utc)

    if accepted_at.tzinfo is None:
        accepted_at = accepted_at.replace(tzinfo=timezone.utc)

    accepted_at_kenya = accepted_at.astimezone(kenya_tz)
    deadline_date = accepted_at_kenya.date() + timedelta(days=1)

    deadline = datetime.combine(
        deadline_date,
        time(hour=10, minute=0),
        tzinfo=kenya_tz,
    )

    return deadline.isoformat()

def round2(value) -> float:
    return round(float(value or 0), 2)


def ensure_account_shape(db, account: dict, session=None) -> dict:
    """Ensure a customer account has the current account fields."""
    if not account:
        return account

    patch = {}

    if "debt_balance" not in account:
        patch["debt_balance"] = round2(account.get("balance", 0))

    if "customer_balance" not in account:
        patch["customer_balance"] = 0.0

    if "mill_card_balance" not in account:
        patch["mill_card_balance"] = 0.0

    if "account_type" not in account:
        patch["account_type"] = "customer_account"

    if patch:
        patch["updated_at"] = now_iso()
        kwargs = {"session": session} if session is not None else {}
        db.credit_customers.update_one(
            {"_id": account["_id"]},
            {"$set": patch},
            **kwargs,
        )
        account.update(patch)

    return account


def create_account_transaction(
    db,
    account: dict,
    tx_type: str,
    amount: float,
    user_id: str | None = None,
    source: str | None = None,
    description: str | None = None,
    metadata: dict | None = None,
    session=None,
):
    tx = {
        "_id": str(uuid.uuid4()),
        "account_id": account["_id"],
        "credit_id": account["_id"],
        "ledger_id": account["_id"],
        "shop_id": account.get("shop_id"),
        "customer_name": account.get("customer_name") or account.get("name"),
        "phone": account.get("phone"),
        "type": tx_type,
        "source": source or tx_type,
        "amount": round2(amount),
        "description": description,
        "metadata": metadata or {},
        "created_by": user_id,
        "created_at": now_iso(),
    }
    kwargs = {"session": session} if session is not None else {}
    db.customer_account_transactions.insert_one(tx, **kwargs)
    return tx


def add_customer_value(
    db,
    account_id: str,
    amount: float,
    source: str,
    user_id: str | None = None,
    description: str | None = None,
):
    """Add cash or M-Pesa stored value to a customer account."""
    if source not in VALUE_SOURCES:
        raise HTTPException(status_code=400, detail="Invalid customer value source")

    amount = round2(amount)
    if amount <= 0:
        raise HTTPException(status_code=400, detail="Amount must be greater than 0")

    account = db.credit_customers.find_one({"_id": account_id})
    if not account:
        raise HTTPException(status_code=404, detail="Customer account not found")

    account = ensure_account_shape(db, account)

    db.credit_customers.update_one(
        {"_id": account_id},
        {
            "$inc": {"customer_balance": amount},
            "$set": {
                "updated_at": now_iso(),
                "account_type": "customer_account",
            },
        },
    )

    return create_account_transaction(
        db,
        account,
        source,
        amount,
        user_id=user_id,
        source=source,
        description=description,
        metadata={},
    )


def _run_account_transaction(db, operation):
    session_context = (
        nullcontext(None)
        if os.getenv("TESTING", "0") == "1"
        else db.client.start_session()
    )

    with session_context as session:
        transaction_context = (
            session.start_transaction()
            if session is not None
            else nullcontext()
        )
        with transaction_context:
            return operation(session)

def _accept_mill_cards_in_transaction(
    db,
    account_id: str,
    card_count: int,
    card_value: float,
    user_id: str | None = None,
    session=None,
):
    """
    Accept company-issued mill cards against a customer's shop account.

    Outstanding debt is reduced first. Any excess becomes Mill Card
    account value, separate from stored cash.
    """
    import math

    if isinstance(card_count, bool) or not isinstance(card_count, int) or card_count <= 0:
        raise HTTPException(status_code=400, detail="card_count must be a positive whole number")

    if isinstance(card_value, bool):
        raise HTTPException(status_code=400, detail="card_value must be greater than 0")

    try:
        card_value = float(card_value)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="card_value must be a number")

    if not math.isfinite(card_value) or card_value <= 0:
        raise HTTPException(status_code=400, detail="card_value must be greater than 0")

    card_value = round2(card_value)
    total_value = round2(card_count * card_value)

    if total_value <= 0:
        raise HTTPException(status_code=400, detail="Total mill-card value must be greater than 0")

    session_kwargs = {"session": session} if session is not None else {}
    account = db.credit_customers.find_one({"_id": account_id}, **session_kwargs)
    if not account:
        raise HTTPException(status_code=404, detail="Customer account not found")

    account = ensure_account_shape(db, account, session=session)

    debt_before = round2(account.get("debt_balance", account.get("balance", 0)))
    mill_card_balance_before = round2(account.get("mill_card_balance", 0))
    amount_paid_before = round2(account.get("amount_paid", 0))

    debt_reduced = round2(min(debt_before, total_value))
    mill_card_credit_added = round2(total_value - debt_reduced)

    debt_after = round2(debt_before - debt_reduced)
    mill_card_balance_after = round2(
        mill_card_balance_before + mill_card_credit_added
    )

    # Preserve legacy repayment compatibility. For older records without
    # total_amount, reconstruct it from the current debt and amount_paid.
    total_amount = round2(
        account.get("total_amount", debt_before + amount_paid_before)
    )
    amount_paid_after = round2(amount_paid_before + debt_reduced)

    update_filter = {
        "_id": account_id,
        "debt_balance": debt_before,
        "mill_card_balance": mill_card_balance_before,
    }

    if "amount_paid" in account:
        update_filter["amount_paid"] = account["amount_paid"]
    else:
        update_filter["amount_paid"] = {"$exists": False}

    result = db.credit_customers.update_one(
        update_filter,
        {
            "$set": {
                "debt_balance": debt_after,
                "balance": debt_after,
                "mill_card_balance": mill_card_balance_after,
                "total_amount": total_amount,
                "amount_paid": amount_paid_after,
                "status": "paid" if debt_after <= 0 else "open",
                "updated_at": now_iso(),
                "account_type": "customer_account",
            }
        },
        **session_kwargs,
    )

    if result.modified_count != 1:
        raise HTTPException(
            status_code=409,
            detail="Customer account changed during mill-card acceptance. Refresh and retry.",
        )

    transaction = create_account_transaction(
        db,
        account,
        "mill_card_acceptance",
        total_value,
        user_id=user_id,
        source="mill_card",
        description=f"Accepted {card_count} mill card(s)",
        metadata={
            "card_count": card_count,
            "card_value": card_value,
            "total_value": total_value,
            "debt_reduced": debt_reduced,
            "mill_card_credit_added": mill_card_credit_added,
            "debt_balance_after": debt_after,
            "mill_card_balance_after": mill_card_balance_after,
        },
        session=session,
    )

    return {
        "transaction": transaction,
        "card_count": card_count,
        "card_value": card_value,
        "total_value": total_value,
        "debt_reduced": debt_reduced,
        "mill_card_credit_added": mill_card_credit_added,
        "debt_balance": debt_after,
        "mill_card_balance": mill_card_balance_after,
    }



def accept_mill_cards(
    db,
    account_id: str,
    card_count: int,
    card_value: float,
    user_id: str | None = None,
):
    return _run_account_transaction(
        db,
        lambda session: _accept_mill_cards_in_transaction(
            db, account_id, card_count, card_value, user_id, session
        ),
    )


def accept_individual_mill_cards(
    db,
    account_id: str,
    cards: list[dict],
    card_value: float,
    cash_payout: float,
    user_id: str | None = None,
):
    """
    Accept individually identified physical mill cards.

    All cards in one submission share an acceptance timestamp
    and submission deadline. Each card retains its own serial
    number and issue date.
    """
    import math
    from datetime import date
    from pymongo.errors import DuplicateKeyError

    if not isinstance(cards, list) or not cards:
        raise HTTPException(
            status_code=400,
            detail="At least one mill card is required",
        )

    try:
        card_value = float(card_value)
        cash_payout = float(cash_payout)
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=400,
            detail="Invalid mill-card value or cash payout",
        )

    if (
        not math.isfinite(card_value)
        or card_value <= 0
        or not math.isfinite(cash_payout)
        or cash_payout < 0
        or cash_payout > card_value
    ):
        raise HTTPException(
            status_code=400,
            detail="Invalid mill-card value or cash payout",
        )

    card_value = round2(card_value)
    cash_payout = round2(cash_payout)

    normalized_cards = []
    seen_serials = set()

    for card in cards:
        if not isinstance(card, dict):
            raise HTTPException(
                status_code=400,
                detail="Each card must be an object",
            )

        serial = str(card.get("serial_number") or "").strip().upper()
        issue_date = str(card.get("issue_date") or "").strip()

        if not serial:
            raise HTTPException(
                status_code=400,
                detail="Every card requires a serial number",
            )

        if serial in seen_serials:
            raise HTTPException(
                status_code=409,
                detail=f"Duplicate serial number in submission: {serial}",
            )

        seen_serials.add(serial)

        try:
            date.fromisoformat(issue_date)
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid issue date for card {serial}",
            )

        normalized_cards.append({
            "serial_number": serial,
            "issue_date": issue_date,
        })

    def operation(session):
        session_kwargs = (
            {"session": session} if session is not None else {}
        )

        account = db.credit_customers.find_one(
            {"_id": account_id},
            **session_kwargs,
        )

        if not account:
            raise HTTPException(
                status_code=404,
                detail="Customer account not found",
            )

        serial_numbers = [
            card["serial_number"] for card in normalized_cards
        ]

        existing = db.mill_cards.find_one(
            {"serial_number": {"$in": serial_numbers}},
            **session_kwargs,
        )

        if existing:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Mill card already accepted: "
                    f"{existing['serial_number']}"
                ),
            )

        accepted_at = datetime.now(timezone.utc)
        accepted_at_iso = accepted_at.isoformat()
        deadline = mill_card_submission_deadline(accepted_at)
        batch_id = str(uuid.uuid4())

        card_documents = []

        for card in normalized_cards:
            card_documents.append({
                "_id": str(uuid.uuid4()),
                "batch_id": batch_id,
                "serial_number": card["serial_number"],
                "issue_date": card["issue_date"],
                "account_id": account_id,
                "customer_name": (
                    account.get("customer_name")
                    or account.get("name")
                ),
                "shop_id": account.get("shop_id"),
                "accepted_by": user_id,
                "accepted_at": accepted_at_iso,
                "submission_deadline": deadline,
                "face_value": card_value,
                "cash_payout": cash_payout,
                "status": "collected",
                "created_at": accepted_at_iso,
            })

        try:
            db.mill_cards.insert_many(
                card_documents,
                ordered=True,
                **session_kwargs,
            )
        except DuplicateKeyError:
            raise HTTPException(
                status_code=409,
                detail="One or more mill cards have already been accepted",
            )

        result = _accept_mill_cards_in_transaction(
            db,
            account_id,
            len(card_documents),
            card_value,
            user_id,
            session,
        )

        result["batch_id"] = batch_id
        result["cards"] = card_documents
        result["submission_deadline"] = deadline
        result["cash_payout_per_card"] = cash_payout

        return result

    return _run_account_transaction(db, operation)


def apply_credit_sale_to_account(
    db,
    account_id: str,
    sale_total: float,
    order_id: str,
    user_id: str | None = None,
    mill_cards_enabled: bool = False,
):
    """
    Apply a POS credit sale atomically to a customer account.

    When Mill Cards are enabled:
      1. Use Mill Card balance first.
      2. Use customer cash/M-Pesa balance second.
      3. Add the remainder to debt.

    When disabled, Mill Card balance remains untouched.
    """
    from pymongo.errors import DuplicateKeyError

    sale_total = round2(sale_total)
    if sale_total <= 0:
        raise HTTPException(
            status_code=400,
            detail="Sale total must be greater than 0",
        )

    def existing_result(existing_tx):
        if round2(existing_tx.get("amount", 0)) != sale_total:
            raise HTTPException(
                status_code=409,
                detail="Order ID has already been used with a different sale amount",
            )

        metadata = existing_tx.get("metadata") or {}
        return {
            "sale_total": sale_total,
            "mill_card_balance_used": round2(
                metadata.get("mill_card_balance_used", 0)
            ),
            "customer_balance_used": round2(
                metadata.get("customer_balance_used", 0)
            ),
            "debt_added": round2(metadata.get("debt_added", 0)),
            "debt_balance": round2(metadata.get("debt_balance_after", 0)),
            "mill_card_balance": round2(
                metadata.get("mill_card_balance_after", 0)
            ),
            "customer_balance": round2(
                metadata.get("customer_balance_after", 0)
            ),
        }

    def operation(session):
        kwargs = {"session": session} if session is not None else {}

        existing_tx = db.customer_account_transactions.find_one(
            {
                "type": "pos_credit_sale",
                "metadata.order_id": order_id,
            },
            **kwargs,
        )

        if existing_tx:
            return existing_result(existing_tx)

        account = db.credit_customers.find_one(
            {"_id": account_id},
            **kwargs,
        )
        if not account:
            raise HTTPException(
                status_code=404,
                detail="Customer account not found",
            )

        account = ensure_account_shape(db, account, session=session)

        mill_card_balance = round2(account.get("mill_card_balance", 0))
        customer_balance = round2(account.get("customer_balance", 0))
        debt_balance = round2(
            account.get("debt_balance", account.get("balance", 0))
        )

        used_mill_card_balance = 0.0
        if mill_cards_enabled is True:
            used_mill_card_balance = round2(
                min(mill_card_balance, sale_total)
            )

        remaining = round2(sale_total - used_mill_card_balance)

        used_customer_balance = round2(
            min(customer_balance, remaining)
        )
        remaining = round2(remaining - used_customer_balance)

        new_mill_card_balance = round2(
            mill_card_balance - used_mill_card_balance
        )
        new_customer_balance = round2(
            customer_balance - used_customer_balance
        )
        new_debt_balance = round2(debt_balance + remaining)

        update_filter = {
            "_id": account_id,
            "debt_balance": debt_balance,
            "customer_balance": customer_balance,
        }

        update_fields = {
            "customer_balance": new_customer_balance,
            "debt_balance": new_debt_balance,
            "balance": new_debt_balance,
            "status": "paid" if new_debt_balance <= 0 else "open",
            "updated_at": now_iso(),
            "account_type": "customer_account",
        }

        if mill_cards_enabled is True:
            update_filter["mill_card_balance"] = mill_card_balance
            update_fields["mill_card_balance"] = new_mill_card_balance

        result = db.credit_customers.update_one(
            update_filter,
            {"$set": update_fields},
            **kwargs,
        )

        if result.matched_count != 1:
            raise HTTPException(
                status_code=409,
                detail="Customer account changed during checkout. Refresh and retry.",
            )

        metadata = {
            "order_id": order_id,
            "sale_total": sale_total,
            "mill_card_balance_used": used_mill_card_balance,
            "customer_balance_used": used_customer_balance,
            "debt_added": remaining,
            "debt_balance_after": new_debt_balance,
            "mill_card_balance_after": new_mill_card_balance,
            "customer_balance_after": new_customer_balance,
        }

        create_account_transaction(
            db,
            account,
            "pos_credit_sale",
            sale_total,
            user_id=user_id,
            source="pos",
            description="POS credit sale",
            metadata=metadata,
            session=session,
        )

        return {
            "sale_total": sale_total,
            "mill_card_balance_used": used_mill_card_balance,
            "customer_balance_used": used_customer_balance,
            "debt_added": remaining,
            "debt_balance": new_debt_balance,
            "mill_card_balance": new_mill_card_balance,
            "customer_balance": new_customer_balance,
        }

    try:
        return _run_account_transaction(db, operation)
    except DuplicateKeyError:
        # The unique POS order index protects simultaneous requests.
        # A competing request may have committed this order first.
        existing_tx = db.customer_account_transactions.find_one(
            {
                "type": "pos_credit_sale",
                "metadata.order_id": order_id,
            }
        )
        if existing_tx:
            return existing_result(existing_tx)
        raise
