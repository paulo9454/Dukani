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
    # The credit record was tenant-validated above. Scope ledger lookups by its
    # unique credit identifier so older history rows without shop_id remain visible.
    scope = {"$or": [{"credit_id": credit_id}, {"ledger_id": credit_id}]}
    rows = list(db.credit_payments_history.find(
        scope,
        {"_id": 1, "amount": 1, "method": 1, "type": 1, "created_at": 1},
    ).sort("created_at", -1).limit(100))
    ledger_rows = list(db.credit_ledger.find(
        scope,
        {"_id": 1, "amount": 1, "signed_amount": 1, "type": 1, "description": 1, "date": 1, "created_at": 1},
    ).sort("created_at", -1).limit(100))
    rows = sorted(rows + ledger_rows, key=lambda row: row.get("created_at") or "", reverse=True)[:100]
    balance = round(float(credit.get("balance") or 0), 2)
    now = datetime.now(timezone.utc).isoformat()

    def transaction_label(row):
        entry_type = row.get("type") or "transaction"
        if row.get("signed_amount") is not None:
            signed = float(row.get("signed_amount") or 0)
        elif entry_type in {"credit_payment", "cash_paid"}:
            signed = -abs(float(row.get("amount") or 0))
        else:
            signed = abs(float(row.get("amount") or 0))
        direction = "Payment" if signed < 0 else "Credit"
        method = row.get("method")
        detail = f" ({method})" if method else ""
        description = row.get("description")
        if description:
            detail += f" — {description}"
        date = row.get("date") or (row.get("created_at") or "")[:10] or "Date unavailable"
        return f"{date}: {direction} KES {abs(signed):,.2f}{detail}"

    statement_lines = [transaction_label(row) for row in rows[:12]]
    transaction_text = "\n".join(statement_lines) if statement_lines else "No transaction details recorded."
    message = (
        f"Hello {credit.get('customer_name') or credit.get('name') or 'Customer'},\n\n"
        f"Credit statement from {shop.get('name') or 'our shop'} as of {now[:10]}:\n\n"
        f"{transaction_text}\n\n"
        f"Outstanding balance: KES {balance:,.2f}\n\n"
        "If you have already paid, kindly contact us so we can update our records. Thank you."
    )
    return {
        "credit_id": credit_id,
        "shop_id": credit.get("shop_id"),
        "shop_name": shop.get("name") or "our shop",
        "customer_name": credit.get("customer_name") or credit.get("name"),
        "phone": credit.get("phone") or "",
        "balance": balance,
        "as_of": now,
        "transactions": rows,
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
