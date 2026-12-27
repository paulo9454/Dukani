"""Owner-managed customer credit statements and reminder preferences."""
from datetime import datetime, timezone
from urllib.parse import quote
import uuid

from fastapi import APIRouter, Body, Depends, HTTPException
from backend.core.deps import require_roles
from backend.db.mongo import get_db
from backend.services.audit import audit_log

router = APIRouter(prefix="/api/credit-statements", tags=["credit-statements"])


def _whatsapp_number(value):
    raw = str(value or "").strip()
    if not raw or not all(ch.isdigit() or ch in "+ ().-" for ch in raw):
        return ""
    digits = "".join(ch for ch in raw if ch.isdigit())
    if digits.startswith("0") and len(digits) == 10:
        return "254" + digits[1:]
    if digits.startswith("254") and len(digits) == 12:
        return digits
    if raw.startswith("+") and 10 <= len(digits) <= 15:
        return digits
    return ""


def _credit_for_user(db, user, credit_id):
    credit = db.credit_customers.find_one({"_id": credit_id})
    if not credit:
        raise HTTPException(status_code=404, detail="Credit record not found")
    shop = db.shops.find_one({"_id": credit.get("shop_id")})
    if not shop:
        raise HTTPException(status_code=404, detail="Shop not found")
    if user["role"] != "admin" and shop.get("owner_id") != user["_id"]:
        raise HTTPException(status_code=403, detail="Not allowed")
    return credit, shop


@router.get("/{credit_id}")
def get_statement(credit_id: str, user=Depends(require_roles("owner", "admin"))):
    db = get_db()
    credit, shop = _credit_for_user(db, user, credit_id)
    scope = {"$or": [{"credit_id": credit_id}, {"ledger_id": credit_id}]}

    payment_rows = list(db.credit_payments_history.find(
        scope,
        {"_id": 1, "amount": 1, "method": 1, "reference": 1, "type": 1, "created_at": 1},
    ).sort("created_at", 1).limit(500))
    ledger_rows = list(db.credit_ledger.find(
        scope,
        {"_id": 1, "amount": 1, "signed_amount": 1, "type": 1, "description": 1,
         "date": 1, "running_balance": 1, "created_at": 1},
    ).sort("created_at", 1).limit(500))

    # POS credit sales are stored as customer-account transactions. Their metadata
    # separates the amount charged to debt from any stored customer balance used.
    account_rows = list(db.customer_account_transactions.find(
        {"$or": [{"account_id": credit_id}, {"credit_id": credit_id}],
         "type": "pos_credit_sale"},
        {"_id": 1, "amount": 1, "type": 1, "description": 1, "metadata": 1, "created_at": 1},
    ).sort("created_at", 1).limit(500))

    debt_events = []
    other_purchases = []
    seen_ids = set()

    for row in payment_rows + ledger_rows:
        row_id = str(row.get("_id"))
        if row_id in seen_ids:
            continue
        seen_ids.add(row_id)
        entry_type = row.get("type") or "transaction"
        if row.get("signed_amount") is not None:
            signed = float(row.get("signed_amount") or 0)
        elif entry_type in {"credit_payment", "cash_paid"}:
            signed = -abs(float(row.get("amount") or 0))
        elif entry_type == "credit_initial":
            # Legacy manual imports may record the amount initially paid.
            signed = -abs(float(row.get("amount") or 0))
        else:
            signed = abs(float(row.get("amount") or 0))
        debt_events.append({
            "id": row_id,
            "date": row.get("date") or row.get("created_at"),
            "type": entry_type,
            "description": row.get("description") or entry_type.replace("_", " ").title(),
            "amount": round(abs(signed), 2),
            "signed_amount": round(signed, 2),
            "method": row.get("method"),
            "reference": row.get("reference"),
            "source": "credit_history",
        })

    for tx in account_rows:
        metadata = tx.get("metadata") or {}
        order_id = metadata.get("order_id")
        order = db.orders.find_one(
            {"_id": order_id, "shop_id": credit.get("shop_id")},
            {"_id": 1, "receipt_number": 1, "items": 1, "total": 1, "created_at": 1},
        ) if order_id else None
        debt_added = round(float(metadata.get("debt_added") or 0), 2)
        stored_value_used = round(float(metadata.get("customer_balance_used") or 0), 2)
        mill_card_used = round(float(metadata.get("mill_card_balance_used") or 0), 2)
        purchase = {
            "id": str(tx.get("_id")),
            "date": tx.get("created_at"),
            "order_id": order_id,
            "receipt_number": (order or {}).get("receipt_number"),
            "items": (order or {}).get("items") or [],
            "sale_total": round(float(metadata.get("sale_total") or tx.get("amount") or 0), 2),
            "debt_added": debt_added,
            "customer_balance_used": stored_value_used,
            "mill_card_balance_used": mill_card_used,
        }
        if debt_added > 0:
            debt_events.append({
                "id": str(tx.get("_id")),
                "date": tx.get("created_at"),
                "type": "credit_purchase",
                "description": "POS credit purchase",
                "amount": debt_added,
                "signed_amount": debt_added,
                "receipt_number": purchase["receipt_number"],
                "order_id": order_id,
                "items": purchase["items"],
                "source": "pos_order" if order else "account_transaction",
            })
        if stored_value_used > 0 or mill_card_used > 0:
            other_purchases.append(purchase)

    debt_events.sort(key=lambda item: str(item.get("date") or ""))
    other_purchases.sort(key=lambda item: str(item.get("date") or ""))

    # Preserve the account's authoritative current debt. Build a chronological
    # running balance from the recorded debt-affecting events for customer review.
    balance = round(float(credit.get("debt_balance", credit.get("balance")) or 0), 2)
    net_recorded_change = round(sum(float(event["signed_amount"]) for event in debt_events), 2)
    opening_balance = round(max(balance - net_recorded_change, 0.0), 2)
    running = opening_balance
    for event in debt_events:
        running = round(max(running + float(event["signed_amount"]), 0.0), 2)
        event["running_balance"] = running
    history_reconciles = (not debt_events) or abs(running - balance) < 0.02
    if debt_events:
        debt_events[-1]["current_balance"] = balance
    now = datetime.now(timezone.utc).isoformat()

    def money(value):
        return f"KES {float(value or 0):,.2f}"

    lines = []
    for event in debt_events[-12:]:
        direction = "Payment" if event["signed_amount"] < 0 else "Credit"
        lines.append(f"{str(event.get('date') or '')[:10]}: {direction} {money(event['amount'])} — {event['description']}")
        if event.get("items"):
            for item in event["items"]:
                name = item.get("name") or "Item"
                qty = item.get("qty") or item.get("quantity") or 1
                subtotal = item.get("subtotal") or item.get("total") or 0
                lines.append(f"  • {name} × {qty}: {money(subtotal)}")
    transaction_text = "\n".join(lines) if lines else "No debt transaction details recorded."
    message = (
        f"Hello {credit.get('customer_name') or credit.get('name') or 'Customer'},\n\n"
        f"Credit statement from {shop.get('name') or 'our shop'} as of {now[:10]}:\n\n"
        f"{transaction_text}\n\nOutstanding balance: {money(balance)}\n\n"
        "If you have already paid, kindly contact us so we can update our records. Thank you."
    )
    return {
        "credit_id": credit_id,
        "shop_id": credit.get("shop_id"),
        "shop_name": shop.get("name") or "our shop",
        "customer_name": credit.get("customer_name") or credit.get("name"),
        "phone": credit.get("phone") or "",
        "balance": balance,
        "opening_balance": opening_balance,
        "history_reconciles": history_reconciles,
        "as_of": now,
        "transactions": debt_events,
        "debt_transactions": debt_events,
        "other_account_purchases": other_purchases,
        "message": message,
        "whatsapp_url": f"https://wa.me/{_whatsapp_number(credit.get('phone'))}?text={quote(message)}" if _whatsapp_number(credit.get("phone")) else f"https://wa.me/?text={quote(message)}",
    }


@router.post("/{credit_id}/prepared")
def record_statement_prepared(credit_id: str, user=Depends(require_roles("owner", "admin"))):
    db = get_db()
    credit, shop = _credit_for_user(db, user, credit_id)
    if float(credit.get("balance") or 0) <= 0:
        raise HTTPException(status_code=400, detail="No outstanding balance")
    now = datetime.now(timezone.utc).isoformat()
    event = {
        "_id": str(uuid.uuid4()),
        "credit_id": credit_id,
        "shop_id": credit["shop_id"],
        "customer_name": credit.get("customer_name") or credit.get("name"),
        "balance": round(float(credit.get("balance") or 0), 2),
        "type": "statement_prepared",
        "status": "prepared_not_confirmed_sent",
        "created_by": user["_id"],
        "created_at": now,
    }
    db.credit_statement_history.insert_one(event)
    audit_log("credit_statement_prepared", actor_id=user["_id"], metadata={
        "credit_id": credit_id, "shop_id": credit["shop_id"], "balance": event["balance"]
    })
    return {"status": event["status"], "created_at": now}


@router.get("/shop/{shop_id}/settings")
def get_reminder_settings(shop_id: str, user=Depends(require_roles("owner", "admin"))):
    db = get_db()
    shop = db.shops.find_one({"_id": shop_id})
    if not shop:
        raise HTTPException(status_code=404, detail="Shop not found")
    if user["role"] != "admin" and shop.get("owner_id") != user["_id"]:
        raise HTTPException(status_code=403, detail="Not allowed")
    return {"enabled": shop.get("credit_reminders_enabled") is True, "interval_days": 14}


@router.put("/shop/{shop_id}/settings")
def update_reminder_settings(shop_id: str, payload: dict = Body(...), user=Depends(require_roles("owner", "admin"))):
    db = get_db()
    shop = db.shops.find_one({"_id": shop_id})
    if not shop:
        raise HTTPException(status_code=404, detail="Shop not found")
    if user["role"] != "admin" and shop.get("owner_id") != user["_id"]:
        raise HTTPException(status_code=403, detail="Not allowed")
    enabled = payload.get("enabled")
    if not isinstance(enabled, bool):
        raise HTTPException(status_code=400, detail="enabled must be true or false")
    db.shops.update_one({"_id": shop_id}, {"$set": {"credit_reminders_enabled": enabled}})
    audit_log("credit_reminder_settings_updated", actor_id=user["_id"], metadata={"shop_id": shop_id, "enabled": enabled})
    return {"enabled": enabled, "interval_days": 14}


@router.get("/{credit_id}/history")
def statement_history(credit_id: str, user=Depends(require_roles("owner", "admin"))):
    db = get_db()
    credit, shop = _credit_for_user(db, user, credit_id)
    return list(db.credit_statement_history.find(
        {"credit_id": credit_id, "shop_id": credit["shop_id"]},
        {"_id": 1, "balance": 1, "type": 1, "status": 1, "created_at": 1},
    ).sort("created_at", -1).limit(50))
