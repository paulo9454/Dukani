from datetime import datetime, timezone, timedelta, time
from contextlib import nullcontext
import os
import uuid

from fastapi import HTTPException


VALUE_SOURCES = {"cash_deposit", "mpesa_deposit", "voucher_deposit", "adjustment"}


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
    """
    Backward-compatible customer account shape.

    Existing records may only have:
      balance, total_amount, amount_paid

    New model adds:
      debt_balance
      customer_balance
      voucher_balance
      voucher_count
    """
    if not account:
        return account

    debt_balance = round2(account.get("debt_balance", account.get("balance", 0)))
    customer_balance = round2(account.get("customer_balance", 0))
    voucher_balance = round2(account.get("voucher_balance", 0))
    voucher_count = float(account.get("voucher_count", 0) or 0)

    patch = {}
    if "debt_balance" not in account:
        patch["debt_balance"] = debt_balance
    if "customer_balance" not in account:
        patch["customer_balance"] = customer_balance
    if "voucher_balance" not in account:
        patch["voucher_balance"] = voucher_balance
    if "voucher_count" not in account:
        patch["voucher_count"] = voucher_count
    if "account_type" not in account:
        patch["account_type"] = "customer_account"

    if patch:
        patch["updated_at"] = now_iso()
        kwargs = {"session": session} if session is not None else {}
        db.credit_customers.update_one(
            {"_id": account["_id"]}, {"$set": patch}, **kwargs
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
    voucher_count: float | None = None,
    voucher_value: float | None = None,
    description: str | None = None,
):
    """
    Adds stored value to a customer account.

    Voucher is not a POS payment method. Voucher deposits become stored value.
    """
    if source not in VALUE_SOURCES:
        raise HTTPException(status_code=400, detail="Invalid customer value source")

    amount = round2(amount)
    if amount <= 0:
        raise HTTPException(status_code=400, detail="Amount must be greater than 0")

    account = db.credit_customers.find_one({"_id": account_id})
    if not account:
        raise HTTPException(status_code=404, detail="Customer account not found")
    account = ensure_account_shape(db, account)

    field = "voucher_balance" if source == "voucher_deposit" else "customer_balance"

    update = {
        "$inc": {field: amount},
        "$set": {
            "updated_at": now_iso(),
            "account_type": "customer_account",
        },
    }

    if source == "voucher_deposit" and voucher_count:
        update["$inc"]["voucher_count"] = float(voucher_count)

    db.credit_customers.update_one({"_id": account_id}, update)

    return create_account_transaction(
        db,
        account,
        source,
        amount,
        user_id=user_id,
        source=source,
        description=description,
        metadata={
            "voucher_count": voucher_count,
            "voucher_value": voucher_value,
        },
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

    Outstanding debt is reduced first. Any excess becomes ordinary
    customer credit. Legacy voucher balances are never changed.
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
    customer_balance_before = round2(account.get("customer_balance", 0))
    amount_paid_before = round2(account.get("amount_paid", 0))

    debt_reduced = round2(min(debt_before, total_value))
    customer_credit_added = round2(total_value - debt_reduced)

    debt_after = round2(debt_before - debt_reduced)
    customer_balance_after = round2(customer_balance_before + customer_credit_added)

    # Preserve legacy repayment compatibility. For older records without
    # total_amount, reconstruct it from the current debt and amount_paid.
    total_amount = round2(
        account.get("total_amount", debt_before + amount_paid_before)
    )
    amount_paid_after = round2(amount_paid_before + debt_reduced)

    update_filter = {
        "_id": account_id,
        "debt_balance": debt_before,
        "customer_balance": customer_balance_before,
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
                "customer_balance": customer_balance_after,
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
            "customer_credit_added": customer_credit_added,
            "debt_balance_after": debt_after,
            "customer_balance_after": customer_balance_after,
        },
        session=session,
    )

    return {
        "transaction": transaction,
        "card_count": card_count,
        "card_value": card_value,
        "total_value": total_value,
        "debt_reduced": debt_reduced,
        "customer_credit_added": customer_credit_added,
        "debt_balance": debt_after,
        "customer_balance": customer_balance_after,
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
):
    """
    POS credit checkout rule:
      1. Use customer_balance first.
      2. Use voucher_balance second.
      3. Only the remaining amount becomes debt.
    """
    sale_total = round2(sale_total)
    if sale_total <= 0:
        raise HTTPException(status_code=400, detail="Sale total must be greater than 0")

    account = db.credit_customers.find_one({"_id": account_id})
    if not account:
        raise HTTPException(status_code=404, detail="Customer account not found")
    account = ensure_account_shape(db, account)

    customer_balance = round2(account.get("customer_balance", 0))
    voucher_balance = round2(account.get("voucher_balance", 0))
    debt_balance = round2(account.get("debt_balance", account.get("balance", 0)))

    used_customer_balance = min(customer_balance, sale_total)
    remaining = round2(sale_total - used_customer_balance)

    used_voucher_balance = min(voucher_balance, remaining)
    remaining = round2(remaining - used_voucher_balance)

    new_customer_balance = round2(customer_balance - used_customer_balance)
    new_voucher_balance = round2(voucher_balance - used_voucher_balance)
    new_debt_balance = round2(debt_balance + remaining)

    status = "paid" if new_debt_balance <= 0 else "open"

    db.credit_customers.update_one(
        {"_id": account_id},
        {"$set": {
            "customer_balance": new_customer_balance,
            "voucher_balance": new_voucher_balance,
            "debt_balance": new_debt_balance,
            "balance": new_debt_balance,  # legacy compatibility
            "status": status,
            "updated_at": now_iso(),
            "account_type": "customer_account",
        }},
    )

    create_account_transaction(
        db,
        account,
        "pos_credit_sale",
        sale_total,
        user_id=user_id,
        source="pos",
        description="POS credit sale",
        metadata={
            "order_id": order_id,
            "sale_total": sale_total,
            "customer_balance_used": used_customer_balance,
            "voucher_balance_used": used_voucher_balance,
            "debt_added": remaining,
            "debt_balance_after": new_debt_balance,
            "customer_balance_after": new_customer_balance,
            "voucher_balance_after": new_voucher_balance,
        },
    )

    return {
        "sale_total": sale_total,
        "customer_balance_used": used_customer_balance,
        "voucher_balance_used": used_voucher_balance,
        "debt_added": remaining,
        "debt_balance": new_debt_balance,
        "customer_balance": new_customer_balance,
        "voucher_balance": new_voucher_balance,
    }
