"""Payments router — Paystack + M-Pesa with live HTTP integration.

Behavior:
  • Persist a `payments` row for every attempt (id, order_id, shop_id, amount,
    currency, status, provider, reference).
  • Mark the linked order: payment_status (pending/success/failed) and order
    status (paid/cancelled). Restore stock on failure.
  • Idempotent callbacks — re-processing the same Paystack webhook or Daraja
    callback is a no-op.

Live integration:
  • Paystack: real /transaction/initialize and /transaction/verify when
    PAYSTACK_SECRET_KEY is present. Webhook signature is verified with
    HMAC-SHA512 against the secret.
  • M-Pesa: real OAuth + STK Push when MPESA_* env vars are present.
  • If env vars are missing, we fall back to a sandbox-safe stub so dev/preview
    flows keep working.
"""
from __future__ import annotations

import os
import uuid
import base64
import hmac
import hashlib
import logging
import json
import math
from datetime import datetime, timedelta, timezone

import httpx
from fastapi import APIRouter, Depends, HTTPException, Body, Request, Header
from backend.core.deps import require_roles, get_current_user_optional, assert_shop_access
from backend.db.mongo import get_db
from backend.services.subscription_service import parse_dt
from backend.services.inventory import restore_order_stock, commit_order_reservation
from backend.services.analytics import (
    already_paid as _already_paid,
    track_event as _track,
    log_error as _log_error,
)


logger = logging.getLogger("payments")
router = APIRouter(prefix="/api/payments", tags=["payments"])


# ─────────────────────────────────────────────────────────────────
# helpers
# ─────────────────────────────────────────────────────────────────
def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _persist_payment(doc: dict) -> dict:
    get_db().payments.insert_one(doc)
    return doc


def _get_order_or_none(order_id: str | None):
    if not order_id:
        return None
    return get_db().orders.find_one({"_id": order_id})


def _authorize_walkin_mill_card_mpesa_order(order: dict, user, phone: str) -> None:
    """Protect walk-in Mill Card M-Pesa payments without changing online checkout."""
    redemption = order.get("mill_card_redemption")
    if not redemption:
        return

    if not user:
        raise HTTPException(status_code=401, detail="Sign in to process this POS payment.")

    shop_id = order.get("shop_id")
    if not shop_id:
        raise HTTPException(status_code=400, detail="Order has no shop assigned.")

    assert_shop_access(user, shop_id)

    expected_phone = (redemption.get("mpesa_phone") or "").strip()
    if not expected_phone:
        raise HTTPException(status_code=409, detail="No M-Pesa phone was saved for this order.")

    if phone != expected_phone:
        raise HTTPException(status_code=403, detail="Phone number does not match the number entered for this Mill Card payment.")


def _order_mpesa_amount(order: dict) -> float:
    """Return the backend-authoritative amount due through M-Pesa."""
    raw_amount = (
        order["mpesa_due"]
        if "mpesa_due" in order
        else order.get("total") or order.get("total_amount")
    )

    try:
        amount = float(raw_amount)
    except (TypeError, ValueError, OverflowError):
        raise HTTPException(
            status_code=400,
            detail="Invalid outstanding M-Pesa amount for this order.",
        )

    if not math.isfinite(amount) or amount <= 0:
        raise HTTPException(
            status_code=400,
            detail="No valid outstanding M-Pesa amount is due for this order.",
        )

    return round(amount, 2)


def _mark_order_payment(order_id: str | None, status: str, method: str, provider: str):
    """Atomically settle an order before applying its inventory side effects."""
    if not order_id or status not in {"pending", "success", "failed"}:
        return False

    db = get_db()
    now = _now_iso()

    current_order = db.orders.find_one(
        {"_id": order_id},
        {"mill_card_redemption": 1},
    )

    stored_method = (
        "mill_card"
        if current_order and current_order.get("mill_card_redemption")
        else method
    )

    if status == "pending":
        result = db.orders.update_one(
            {
                "_id": order_id,
                "payment_status": "pending",
                "inventory_resolution": {"$exists": False},
            },
            {
                "$set": {
                    "payment_status": "pending",
                    "payment_method": stored_method,
                    "payment_provider": provider,
                    "payment_updated_at": now,
                }
            },
        )
        return bool(result.matched_count)

    resolution = "committed" if status == "success" else "restored"
    order_status = "paid" if status == "success" else "cancelled"

    result = db.orders.update_one(
        {
            "_id": order_id,
            "payment_status": "pending",
            "$or": [
                {"inventory_resolution": {"$exists": False}},
                {"inventory_resolution": resolution},
            ],
        },
        {
            "$set": {
                "payment_status": status,
                "payment_method": stored_method,
                "payment_provider": provider,
                "payment_updated_at": now,
                "status": order_status,
                "inventory_resolution": resolution,
            }
        },
    )

    if not result.matched_count:
        current = db.orders.find_one({"_id": order_id})
        if not current or current.get("inventory_resolution") != resolution:
            return False
        if current.get("payment_status") != status:
            return False

    if status == "success":
        return commit_order_reservation(order_id)

    return restore_order_stock(order_id)


def _idempotent_settle(reference: str, status: str) -> tuple[bool, dict | None]:
    """Atomically claim a pending M-Pesa payment for callback settlement.

    Returns (already_handled, payment). A processing claim can be recovered
    after its two-minute lease expires if Daraja delivers the callback again.
    """
    if status not in {"success", "failed"}:
        return True, None

    db = get_db()
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    lease_until = (now + timedelta(minutes=2)).isoformat()

    claimed = db.payments.find_one_and_update(
        {
            "reference": reference,
            "provider": "mpesa",
            "status": "pending",
            "$or": [
                {"mpesa_callback_state": {"$exists": False}},
                {"mpesa_callback_state": "pending"},
                {
                    "mpesa_callback_state": "processing",
                    "mpesa_callback_lease_until": {"$lte": now_iso},
                },
            ],
        },
        {
            "$set": {
                "mpesa_callback_state": "processing",
                "mpesa_callback_lease_until": lease_until,
                "mpesa_callback_attempted_at": now_iso,
            }
        },
        return_document=True,
    )

    if claimed:
        return False, claimed

    record = db.payments.find_one({"reference": reference, "provider": "mpesa"})
    return True, record


def _paystack_live() -> bool:
    return bool(os.getenv("PAYSTACK_SECRET_KEY"))


@router.post("/paystack/initialize")
def paystack_initialize(
    payload: dict = Body(...),
    user=Depends(get_current_user_optional),
):
    amount = payload.get("amount")
    email = payload.get("email")
    order_id = payload.get("order_id")
    shop_id = payload.get("shop_id")
    # Optional subscription metadata — set by /owner/shops/{id}/subscribe
    subscription_plan = payload.get("subscription_plan")
    payment_type = payload.get("payment_type") or ("subscription" if subscription_plan else "order")

    if not email:
        raise HTTPException(status_code=400, detail="email is required")
    if _already_paid(order_id):
        raise HTTPException(status_code=409, detail="This order is already paid.")
    order = _get_order_or_none(order_id)
    if order:
        amount = float(order.get("total") or order.get("total_amount") or 0)
        shop_id = order.get("shop_id")
    if not amount:
        raise HTTPException(status_code=400, detail="amount or order_id is required")

    reference = f"PSK-{uuid.uuid4().hex[:14]}"
    metadata = {
        "order_id": order_id,
        "shop_id": shop_id,
        "payment_type": payment_type,
    }
    if subscription_plan:
        metadata["subscription_plan"] = subscription_plan
        metadata["user_id"] = user["_id"] if user else None

    record = {
        "_id": str(uuid.uuid4()),
        "reference": reference,
        "provider": "paystack",
        "amount": float(amount),
        "currency": payload.get("currency", "KES"),
        "shop_id": shop_id,
        "order_id": order_id,
        "user_id": user["_id"] if user else None,
        "email": email,
        "status": "pending",
        "created_at": _now_iso(),
        "payment_type": payment_type,
        "subscription_plan": subscription_plan,
    }
    _persist_payment(record)
    if order_id:
        _mark_order_payment(order_id, "pending", "card", "paystack")

    public_key = os.getenv("PAYSTACK_PUBLIC_KEY", "")
    authorization_url = None

    if _paystack_live():
        try:
            resp = httpx.post(
                "https://api.paystack.co/transaction/initialize",
                headers={
                    "Authorization": f"Bearer {os.environ['PAYSTACK_SECRET_KEY']}",
                    "Content-Type": "application/json",
                },
                json={
                    "amount": int(round(float(amount) * 100)),
                    "email": email,
                    "currency": record["currency"],
                    "reference": reference,
                    "metadata": metadata,
                    "callback_url": payload.get("callback_url"),
                },
                timeout=15,
            )
            data = resp.json()
            if resp.status_code >= 400 or not data.get("status"):
                logger.error("paystack init failed: %s", data)
            authorization_url = (data.get("data") or {}).get("authorization_url")
            logger.info(
                "paystack init ok reference=%s shop_id=%s plan=%s amount=%s",
                reference, shop_id, subscription_plan, record["amount"],
            )
        except Exception as exc:
            logger.exception("paystack init exception: %s", exc)

    return {
        "status": "initialized",
        "reference": reference,
        "order_id": order_id,
        "amount": record["amount"],
        "currency": record["currency"],
        "public_key": public_key,
        "authorization_url": authorization_url,
        "provider": "paystack",
    }



def _activate_subscription(payment: dict) -> bool:
    """Activate or renew a subscription exactly once per successful payment.

    The activation dates are persisted on the payment before updating the
    shop and subscription records. Retries therefore reuse the same dates.
    """
    if payment.get("status") != "success":
        return False

    if payment.get("subscription_activated_at"):
        return False

    reference = payment.get("reference")
    if not reference:
        return False

    db = get_db()
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    lease_until = (now + timedelta(minutes=2)).isoformat()

    # Always reload the payment to avoid relying on stale webhook/verify data.
    current_payment = db.payments.find_one({"reference": reference})
    if not current_payment or current_payment.get("status") != "success":
        return False

    if current_payment.get("subscription_activated_at"):
        return False

    plan = current_payment.get("subscription_plan")
    shop_id = current_payment.get("shop_id")

    if not plan or not shop_id:
        return False

    if plan not in {"pos", "pos_online"}:
        logger.warning("refusing to activate unknown plan: %s", plan)
        return False

    # Atomically claim activation. A concurrent request must wait until
    # this worker finishes or its two-minute lease expires.
    claimed = db.payments.find_one_and_update(
        {
            "reference": reference,
            "status": "success",
            "subscription_activated_at": {"$exists": False},
            "$or": [
                {"subscription_activation_state": {"$exists": False}},
                {"subscription_activation_state": "pending"},
                {
                    "subscription_activation_state": "processing",
                    "subscription_activation_lease_until": {"$lte": now_iso},
                },
            ],
        },
        {
            "$set": {
                "subscription_activation_state": "processing",
                "subscription_activation_lease_until": lease_until,
            }
        },
        return_document=True,
    )

    if not claimed:
        return False

    try:
        # Reuse dates already calculated by an earlier attempt.
        start = parse_dt(claimed.get("subscription_activation_start"))
        end = parse_dt(claimed.get("subscription_activation_end"))

        if not start or not end:
            shop = db.shops.find_one({"_id": shop_id}) or {}
            sub = db.subscriptions.find_one({"shop_id": shop_id}) or {}

            current_expiry = (
                parse_dt(sub.get("subscription_end"))
                or parse_dt(sub.get("paid_until"))
                or parse_dt(shop.get("subscription_end"))
                or parse_dt(shop.get("paid_until"))
            )

            renewing_active_period = bool(
                current_expiry and current_expiry > now
            )

            if renewing_active_period:
                start = (
                    parse_dt(sub.get("subscription_start"))
                    or parse_dt(shop.get("subscription_start"))
                    or now
                )
                base_date = current_expiry
            else:
                start = now
                base_date = now

            end = base_date + timedelta(days=30)

            # Save the dates before touching the shop/subscription.
            # Any retry will use these exact same dates.
            saved = db.payments.update_one(
                {
                    "reference": reference,
                    "subscription_activation_state": "processing",
                    "subscription_activation_lease_until": lease_until,
                },
                {
                    "$set": {
                        "subscription_activation_start": start.isoformat(),
                        "subscription_activation_end": end.isoformat(),
                    }
                },
            )

            if not saved.matched_count:
                return False

        online = plan == "pos_online"

        db.shops.update_one(
            {"_id": shop_id},
            {
                "$set": {
                    "subscription_plan": plan,
                    "subscription_status": "active",
                    "online_enabled": online,
                    "is_online_enabled": online,
                    "subscription_start": start.isoformat(),
                    "subscription_end": end.isoformat(),
                    "subscription_last_reference": reference,
                }
            },
        )

        db.subscriptions.update_one(
            {"shop_id": shop_id},
            {
                "$set": {
                    "shop_id": shop_id,
                    "plan": plan,
                    "status": "active",
                    "is_paid": True,
                    "payment_reference": reference,
                    "subscription_start": start.isoformat(),
                    "subscription_end": end.isoformat(),
                    "updated_at": now_iso,
                }
            },
            upsert=True,
        )

        # Mark completion only after both records have been updated.
        db.payments.update_one(
            {
                "reference": reference,
                "subscription_activation_state": "processing",
            },
            {
                "$set": {
                    "subscription_activated_at": now_iso,
                    "subscription_activation_state": "completed",
                },
                "$unset": {
                    "subscription_activation_lease_until": "",
                },
            },
        )

        logger.info(
            "subscription activated shop=%s plan=%s reference=%s",
            shop_id,
            plan,
            reference,
        )
        return True

    except Exception:
        logger.exception(
            "subscription activation failed; it can be retried reference=%s",
            reference,
        )
        return False

@router.post("/paystack/verify")
def paystack_verify(
    reference: str | None = None,
    payload: dict | None = Body(default=None),
    user=Depends(get_current_user_optional),
):
    ref = reference or ((payload or {}).get("reference"))
    if not ref:
        raise HTTPException(status_code=400, detail="reference is required")

    db = get_db()
    record = db.payments.find_one({"reference": ref})

    if not record:
        raise HTTPException(status_code=404, detail="Unknown payment reference")

    if record.get("provider") != "paystack":
        raise HTTPException(status_code=400, detail="Payment reference is not Paystack")

    if record.get("status") in {"success", "failed"}:
        activated = False

        if record["status"] == "success":
            activated = _activate_subscription(record)

        return {
            "verified": record["status"] == "success",
            "status": record["status"],
            "reference": ref,
            "provider": "paystack",
            "order_id": record.get("order_id"),
            "amount": record.get("amount"),
            "idempotent": True,
            "subscription_activated": activated,
        }

    status = None

    if _paystack_live():
        try:
            resp = httpx.get(
                f"https://api.paystack.co/transaction/verify/{ref}",
                headers={"Authorization": f"Bearer {os.environ['PAYSTACK_SECRET_KEY']}"},
                timeout=15,
            )
            resp.raise_for_status()

            data = resp.json()

            if not isinstance(data, dict) or not data.get("status"):
                raise ValueError("Invalid Paystack verification response")

            tx = data.get("data") or {}
            if not isinstance(tx, dict):
                raise ValueError("Invalid Paystack transaction data")

            if tx.get("reference") != ref:
                logger.error(
                    "Paystack reference mismatch requested=%s returned=%s",
                    ref,
                    tx.get("reference"),
                )
                raise HTTPException(
                    status_code=409,
                    detail="Payment reference mismatch; payment remains pending",
                )

            paystack_status = tx.get("status")

            if paystack_status == "success":
                provider_amount = float(tx.get("amount") or 0) / 100.0
                expected_amount = float(record.get("amount") or 0)
                provider_currency = tx.get("currency")
                expected_currency = record.get("currency") or "KES"

                if (
                    round(provider_amount, 2) != round(expected_amount, 2)
                    or provider_currency != expected_currency
                ):
                    logger.error(
                        "Paystack amount/currency mismatch reference=%s",
                        ref,
                    )
                    raise HTTPException(
                        status_code=409,
                        detail="Payment verification mismatch; payment remains pending",
                    )

                status = "success"

            elif paystack_status in {"failed", "abandoned"}:
                status = "failed"

            else:
                raise HTTPException(
                    status_code=409,
                    detail="Payment is not yet confirmed; retry verification later",
                )

        except HTTPException:
            raise

        except Exception:
            logger.exception("Paystack verification error reference=%s", ref)
            raise HTTPException(
                status_code=502,
                detail="Unable to verify payment with Paystack; retry later",
            )

    else:
        if os.getenv("DUKAYKO_DEV", "").strip().lower() in {"1", "true", "yes"}:
            status = "failed" if str(ref).lower().startswith("fail") else "success"
        else:
            raise HTTPException(
                status_code=503,
                detail="Paystack verification is not configured",
            )
    db.payments.update_one(
        {
            "reference": ref,
            "provider": "paystack",
            "status": {"$nin": ["success", "failed"]},
        },
        {
            "$set": {
                "status": status,
                "verified_at": _now_iso(),
                "verified_by": user["_id"] if user else None,
            }
        },
    )

    fresh = db.payments.find_one({"reference": ref})

    if not fresh:
        raise HTTPException(status_code=404, detail="Payment record not found")

    status = fresh.get("status")

    _mark_order_payment(
        fresh.get("order_id"),
        status,
        "card",
        "paystack",
    )

    activated = False

    if status == "success":
        activated = _activate_subscription(fresh)

    return {
        "verified": status == "success",
        "status": status,
        "reference": ref,
        "provider": "paystack",
        "order_id": fresh.get("order_id"),
        "amount": fresh.get("amount"),
        "idempotent": False,
        "subscription_activated": activated,
    }


@router.post("/paystack/webhook")
async def paystack_webhook(
    request: Request,
    x_paystack_signature: str | None = Header(default=None, alias="X-Paystack-Signature"),
):
    """Paystack webhook with signature and settlement safeguards."""
    raw = await request.body()
    secret = os.getenv("PAYSTACK_SECRET_KEY", "").strip()

    if not secret:
        logger.error("Paystack webhook rejected: PAYSTACK_SECRET_KEY is not configured")
        raise HTTPException(
            status_code=503,
            detail="Paystack webhook is not configured",
        )

    expected = hmac.new(
        secret.encode(),
        raw,
        hashlib.sha512,
    ).hexdigest()

    if (
        not x_paystack_signature
        or not hmac.compare_digest(expected, x_paystack_signature)
    ):
        raise HTTPException(
            status_code=401,
            detail="Invalid signature",
        )

    try:
        payload = json.loads(raw.decode())
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON")

    event = payload.get("event")
    data = payload.get("data") or {}

    if event not in {"charge.success", "charge.failed"}:
        return {"ok": True, "ignored": "unsupported_event"}

    reference = data.get("reference")
    if not reference:
        return {"ok": True, "ignored": "missing_reference"}

    db = get_db()
    record = db.payments.find_one({"reference": reference})

    if not record:
        return {"ok": True, "ignored": "unknown_reference"}

    if record.get("provider") != "paystack":
        return {"ok": True, "ignored": "wrong_provider"}

    current_status = record.get("status")

    if event == "charge.success":
        try:
            provider_amount = float(data.get("amount") or 0) / 100.0
            expected_amount = float(record.get("amount") or 0)
            provider_currency = data.get("currency")
            expected_currency = record.get("currency") or "KES"
            amount_matches = round(provider_amount, 2) == round(expected_amount, 2)
            currency_matches = provider_currency == expected_currency
        except (TypeError, ValueError):
            amount_matches = False
            currency_matches = False

        if not amount_matches or not currency_matches:
            logger.error("Paystack amount/currency mismatch reference=%s", reference)
            return {"ok": True, "ignored": "amount_currency_mismatch"}

    incoming_status = "success" if event == "charge.success" else "failed"

    if current_status in {"success", "failed"} and current_status != incoming_status:
        logger.warning(
            "Paystack settlement conflict reference=%s existing=%s incoming=%s",
            reference, current_status, incoming_status,
        )
        return {"ok": True, "idempotent": True}

    if current_status not in {"success", "failed"}:
        db.payments.update_one(
            {
                "reference": reference,
                "provider": "paystack",
                "status": {"$nin": ["success", "failed"]},
            },
            {"$set": {
                "status": incoming_status,
                "webhook_event": event,
                "webhook_at": _now_iso(),
                "webhook_payload": payload,
            }},
        )

    fresh = db.payments.find_one({"reference": reference})
    if not fresh:
        return {"ok": True, "ignored": "payment_not_found"}

    if fresh.get("status") != "success":
        _mark_order_payment(fresh.get("order_id"), "failed", "card", "paystack")
        return {"ok": True, "subscription_activated": False}

    meta = data.get("metadata") or {}
    if isinstance(meta, dict):
        merge = {
            key: meta[key]
            for key in ("subscription_plan", "shop_id", "payment_type")
            if meta.get(key) and not fresh.get(key)
        }
        if merge:
            db.payments.update_one(
                {"reference": reference},
                {"$set": merge},
            )

    fresh = db.payments.find_one({"reference": reference})
    activated = _activate_subscription(fresh)

    _mark_order_payment(fresh.get("order_id"), "success", "card", "paystack")

    return {
        "ok": True,
        "subscription_activated": activated,
        "idempotent": current_status == "success",
    }


# ─────────────────────────────────────────────────────────────────
# M-PESA (Safaricom Daraja) — per-shop config with env fallback
# ─────────────────────────────────────────────────────────────────
MPESA_MAX_RETRIES = 3
MPESA_RETRY_COOLDOWN_SECS = 15  # prevents STK-push spam


def _mpesa_cfg(shop: dict | None) -> dict:
    """Resolve M-Pesa config. Shop-level fields win over env vars so each
    owner can wire their own PayBill/Till. Falls back to env (useful in
    dev/sandbox). Returns dict with consumer_key/consumer_secret/shortcode/
    passkey/env/business_name — or empty strings when unset."""
    shop = shop or {}
    return {
        "consumer_key": shop.get("mpesa_consumer_key") or os.getenv("MPESA_CONSUMER_KEY", ""),
        "consumer_secret": shop.get("mpesa_consumer_secret") or os.getenv("MPESA_CONSUMER_SECRET", ""),
        "shortcode": shop.get("mpesa_shortcode") or os.getenv("MPESA_SHORTCODE", ""),
        "passkey": shop.get("mpesa_passkey") or os.getenv("MPESA_PASSKEY", ""),
        "env": shop.get("mpesa_env") or os.getenv("MPESA_ENV", "sandbox"),
        "business_name": shop.get("mpesa_business_name") or shop.get("name") or "Dukayko",
    }


def _mpesa_cfg_complete(cfg: dict) -> bool:
    return bool(cfg["consumer_key"] and cfg["consumer_secret"]
                and cfg["shortcode"] and cfg["passkey"])


def _mpesa_token_for(cfg: dict) -> str | None:
    try:
        host = "https://api.safaricom.co.ke" if cfg["env"] == "production" else "https://sandbox.safaricom.co.ke"
        resp = httpx.get(
            f"{host}/oauth/v1/generate?grant_type=client_credentials",
            auth=(cfg["consumer_key"], cfg["consumer_secret"]),
            timeout=15,
        )
        return (resp.json() or {}).get("access_token")
    except Exception as exc:
        logger.exception("mpesa token error: %s", exc)
        return None


def _stk_push(cfg: dict, order_id: str | None, amount: float, phone: str) -> tuple[str, dict | None]:
    """Fire a Daraja STK push using the given shop config. Returns
    (checkout_request_id, raw_response). When cfg is incomplete we fall back
    to a sandbox-safe stub so dev/preview keeps flowing."""
    checkout_request_id = f"MPESA-{uuid.uuid4().hex[:16]}"
    if not _mpesa_cfg_complete(cfg):
        return checkout_request_id, None
    try:
        token = _mpesa_token_for(cfg)
        if not token:
            return checkout_request_id, None
        host = "https://api.safaricom.co.ke" if cfg["env"] == "production" else "https://sandbox.safaricom.co.ke"
        ts = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
        pwd = base64.b64encode(f"{cfg['shortcode']}{cfg['passkey']}{ts}".encode()).decode()
        resp = httpx.post(
            f"{host}/mpesa/stkpush/v1/processrequest",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "BusinessShortCode": cfg["shortcode"],
                "Password": pwd,
                "Timestamp": ts,
                "TransactionType": "CustomerPayBillOnline",
                "Amount": int(round(float(amount))),
                "PartyA": phone,
                "PartyB": cfg["shortcode"],
                "PhoneNumber": phone,
                "CallBackURL": os.getenv("MPESA_CALLBACK_URL", ""),
                "AccountReference": (order_id or checkout_request_id)[:12],
                "TransactionDesc": f"{cfg['business_name']} order payment"[:20],
            },
            timeout=20,
        )
        daraja = resp.json()
        daraja_id = daraja.get("CheckoutRequestID")
        return (daraja_id or checkout_request_id), daraja
    except Exception as exc:
        logger.exception("mpesa stk push exception: %s", exc)
        return checkout_request_id, None



def _require_accepted_stk_response(
    checkout_request_id: str,
    daraja_response: dict | None,
) -> str:
    """Reject STK attempts unless Daraja explicitly accepts the request."""
    if not isinstance(daraja_response, dict):
        raise HTTPException(
            status_code=502,
            detail="Safaricom did not confirm the M-Pesa request. Please try again.",
        )

    response_code = str(daraja_response.get("ResponseCode", "")).strip()
    daraja_id = str(daraja_response.get("CheckoutRequestID") or "").strip()

    if response_code != "0" or not daraja_id or daraja_id != checkout_request_id:
        reason = (
            daraja_response.get("ResponseDescription")
            or daraja_response.get("errorMessage")
            or "Safaricom rejected or did not confirm the request."
        )
        raise HTTPException(
            status_code=502,
            detail=f"M-Pesa request was not accepted: {reason}",
        )

    return daraja_id



def _claim_mpesa_stk_order(db, order_id: str, retry: bool = False):
    """Atomically reserve an order for one short-lived M-Pesa STK request."""
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    token = str(uuid.uuid4())

    query = {
        "_id": order_id,
        "payment_status": "pending",
        "status": {"$in": ["pending", "created"]},
        "inventory_resolution": {"$exists": False},
        "stock_restored": {"$ne": True},
        "reservation_committed": {"$ne": True},
        "$and": [{
            "$or": [
                {"mpesa_stk_lock_until": {"$exists": False}},
                {"mpesa_stk_lock_until": None},
                {"mpesa_stk_lock_until": {"$lte": now_iso}},
            ]
        }],
    }

    update = {
        "$set": {
            "mpesa_stk_lock_token": token,
            "mpesa_stk_lock_until": (
                now + timedelta(minutes=2)
            ).isoformat(),
        }
    }

    if retry:
        query["$and"].extend([
            {
                "$or": [
                    {"mpesa_retry_count": {"$exists": False}},
                    {"mpesa_retry_count": {"$lt": MPESA_MAX_RETRIES}},
                ]
            },
            {
                "$or": [
                    {"last_stk_at": {"$exists": False}},
                    {"last_stk_at": None},
                    {
                        "last_stk_at": {
                            "$lte": (
                                now - timedelta(
                                    seconds=MPESA_RETRY_COOLDOWN_SECS
                                )
                            ).isoformat()
                        }
                    },
                ]
            },
        ])
        update["$inc"] = {"mpesa_retry_count": 1}

    result = db.orders.update_one(query, update)
    if not result.matched_count:
        return None

    claimed = db.orders.find_one({"_id": order_id})
    return {
        "token": token,
        "retry_count": int((claimed or {}).get("mpesa_retry_count") or 0),
    }


def _release_mpesa_stk_order(db, order_id: str, token: str):
    """Release only the lock owned by this STK request."""
    db.orders.update_one(
        {"_id": order_id, "mpesa_stk_lock_token": token},
        {
            "$set": {"last_stk_at": _now_iso()},
            "$unset": {
                "mpesa_stk_lock_token": "",
                "mpesa_stk_lock_until": "",
            },
        },
    )

@router.post("/mpesa/stk-push")
def mpesa_stk_push(
    payload: dict = Body(...),
    user=Depends(get_current_user_optional),
):
    phone = (payload.get("phone") or payload.get("phone_number") or "").strip()
    amount = payload.get("amount")
    order_id = payload.get("order_id")
    shop_id = payload.get("shop_id")

    if not phone:
        raise HTTPException(status_code=400, detail="phone is required")
    if _already_paid(order_id):
        raise HTTPException(status_code=409, detail="This order is already paid.")

    db = get_db()
    order = _get_order_or_none(order_id)
    if order_id and not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if order:
        _authorize_walkin_mill_card_mpesa_order(order, user, phone)
        amount = _order_mpesa_amount(order)
        shop_id = order.get("shop_id")
    if not amount:
        raise HTTPException(status_code=400, detail="amount or order_id is required")

    shop = db.shops.find_one({"_id": shop_id}) if shop_id else None
    cfg = _mpesa_cfg(shop)

    if shop and not _mpesa_cfg_complete(cfg) and not os.getenv("MPESA_CONSUMER_KEY"):
        raise HTTPException(
            status_code=503,
            detail="Shop has not configured M-Pesa yet. Ask the owner to add their Daraja keys in Shop Settings.",
        )

    claim = None
    if order_id:
        claim = _claim_mpesa_stk_order(db, order_id)
        if not claim:
            latest = db.orders.find_one({"_id": order_id})
            if latest and latest.get("payment_status") == "success":
                raise HTTPException(status_code=409, detail="This order is already paid.")
            raise HTTPException(
                status_code=409,
                detail="This order is no longer eligible for M-Pesa payment. Please create a new checkout.",
            )

    try:
        checkout_request_id, daraja_response = _stk_push(
            cfg, order_id, amount, phone
        )
        checkout_request_id = _require_accepted_stk_response(
            checkout_request_id, daraja_response
        )

        record = {
            "_id": str(uuid.uuid4()),
            "reference": checkout_request_id,
            "provider": "mpesa",
            "amount": float(amount),
            "currency": "KES",
            "shop_id": shop_id,
            "order_id": order_id,
            "user_id": user["_id"] if user else None,
            "phone": phone,
            "status": "pending",
            "created_at": _now_iso(),
            "daraja_response": daraja_response,
            "retry_count": 0,
        }
        _persist_payment(record)

        return {
            "status": "initiated",
            "reference": checkout_request_id,
            "shortcode": cfg["shortcode"],
            "amount": record["amount"],
            "phone": phone,
            "order_id": order_id,
            "provider": "mpesa",
            "message": "Check your phone to complete the M-Pesa payment",
        }
    finally:
        if claim:
            _release_mpesa_stk_order(db, order_id, claim["token"])


@router.post("/mpesa/retry")
def mpesa_retry(
    payload: dict = Body(...),
    user=Depends(get_current_user_optional),
):
    """Retry an STK push without reopening or changing an order's payment state."""
    order_id = (payload.get("order_id") or "").strip()
    phone = (payload.get("phone") or payload.get("phone_number") or "").strip()

    if not order_id:
        raise HTTPException(status_code=400, detail="order_id is required")
    if not phone:
        raise HTTPException(status_code=400, detail="phone is required")

    db = get_db()
    order = db.orders.find_one({"_id": order_id})
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    _authorize_walkin_mill_card_mpesa_order(order, user, phone)
    if order.get("payment_status") == "success":
        raise HTTPException(status_code=409, detail="This order is already paid.")

    info = order.get("customer_info") or {}
    order_phone = (info.get("phone") or order.get("phone_number") or "").strip()
    if order_phone and order_phone != phone:
        if not user or user.get("role") not in {"owner", "admin", "partner"}:
            raise HTTPException(status_code=403, detail="Phone does not match this order")

    amount = _order_mpesa_amount(order)
    shop = db.shops.find_one({"_id": order.get("shop_id")}) if order.get("shop_id") else None
    cfg = _mpesa_cfg(shop)

    if shop and not _mpesa_cfg_complete(cfg) and not os.getenv("MPESA_CONSUMER_KEY"):
        raise HTTPException(
            status_code=503,
            detail="Shop has not configured M-Pesa yet.",
        )

    claim = _claim_mpesa_stk_order(db, order_id, retry=True)
    if not claim:
        latest = db.orders.find_one({"_id": order_id}) or {}
        if latest.get("payment_status") == "success":
            raise HTTPException(status_code=409, detail="This order is already paid.")

        retry_count = int(latest.get("mpesa_retry_count") or 0)
        if retry_count >= MPESA_MAX_RETRIES:
            raise HTTPException(
                status_code=429,
                detail=f"M-Pesa retry limit reached ({MPESA_MAX_RETRIES}). Please start a new checkout.",
            )

        last_stk = latest.get("last_stk_at")
        if last_stk:
            try:
                last_dt = datetime.fromisoformat(
                    str(last_stk).replace("Z", "+00:00")
                )
                if last_dt.tzinfo is None:
                    last_dt = last_dt.replace(tzinfo=timezone.utc)
                if (
                    datetime.now(timezone.utc) - last_dt
                ).total_seconds() < MPESA_RETRY_COOLDOWN_SECS:
                    raise HTTPException(
                        status_code=429,
                        detail="Please wait a few seconds before retrying.",
                    )
            except ValueError:
                pass

        raise HTTPException(
            status_code=409,
            detail="This order is no longer eligible for M-Pesa retry.",
        )

    retry_count = claim["retry_count"]

    try:
        checkout_request_id, daraja_response = _stk_push(
            cfg, order_id, amount, phone
        )
        checkout_request_id = _require_accepted_stk_response(
            checkout_request_id, daraja_response
        )

        _persist_payment({
            "_id": str(uuid.uuid4()),
            "reference": checkout_request_id,
            "provider": "mpesa",
            "amount": amount,
            "currency": "KES",
            "shop_id": order.get("shop_id"),
            "order_id": order_id,
            "user_id": user["_id"] if user else None,
            "phone": phone,
            "status": "pending",
            "created_at": _now_iso(),
            "daraja_response": daraja_response,
            "is_retry": True,
            "retry_count": retry_count,
        })

        return {
            "success": True,
            "reference": checkout_request_id,
            "retries_left": MPESA_MAX_RETRIES - retry_count,
            "message": "New M-Pesa prompt sent. Check your phone.",
        }
    finally:
        _release_mpesa_stk_order(db, order_id, claim["token"])


@router.post("/mpesa/callback")
def mpesa_callback(payload: dict = Body(...)):
    """Process Daraja callbacks once; safely acknowledge duplicates."""
    db = get_db()
    body = payload.get("Body") or {}
    cb = body.get("stkCallback") or {}
    ref = cb.get("CheckoutRequestID")
    result_code = cb.get("ResultCode")

    if not ref or result_code is None:
        return {"ResultCode": 0, "ResultDesc": "Accepted"}

    status = "success" if result_code == 0 else "failed"

    # Verify successful Daraja callbacks against the amount persisted
    # when the STK request was initiated. Never trust callback success alone.
    if status == "success":
        payment_record = db.payments.find_one({
            "reference": ref,
            "provider": "mpesa",
        })

        stk_callback = cb
        metadata = stk_callback.get("CallbackMetadata") or {}
        metadata_items = metadata.get("Item") or []

        callback_amount = next(
            (
                item.get("Value")
                for item in metadata_items
                if item.get("Name") == "Amount"
            ),
            None,
        )

        try:
            if (
                isinstance(callback_amount, bool)
                or callback_amount is None
                or not payment_record
                or payment_record.get("amount") is None
            ):
                raise ValueError("Missing callback or saved payment amount")

            reported_amount = float(callback_amount)
            expected_amount = float(payment_record["amount"])

            if (
                not math.isfinite(reported_amount)
                or not math.isfinite(expected_amount)
                or reported_amount <= 0
                or expected_amount <= 0
                or round(reported_amount, 2) != round(expected_amount, 2)
            ):
                raise ValueError(
                    f"Amount mismatch: received={reported_amount}, "
                    f"expected={expected_amount}"
                )

        except (TypeError, ValueError, OverflowError) as exc:
            logger.warning(
                "M-Pesa callback amount verification failed ref=%s: %s",
                ref,
                exc,
            )
            return {
                "ResultCode": 0,
                "ResultDesc": "Accepted; payment remains pending for verification",
            }

    already, record = _idempotent_settle(ref, status)

    if already:
        return {"ResultCode": 0, "ResultDesc": "Accepted (idempotent)"}

    if not record:
        return {"ResultCode": 0, "ResultDesc": "Accepted (unknown reference)"}

    try:
        # Apply the existing order settlement behaviour.
        _mark_order_payment(record.get("order_id"), status, "mpesa", "mpesa")

        # Credit repayments are applied only once per Daraja reference.
        if status == "success" and record.get("payment_type") == "credit_settlement":
            ledger_id = record.get("credit_id") or record.get("credit_ledger_id")
            amt = float(record.get("amount") or 0)

            if not ledger_id or amt <= 0:
                raise ValueError(f"Invalid credit settlement payment: {ref}")

            # The reference marker and balance change are one atomic update.
            updated = db.credit_customers.find_one_and_update(
                {
                    "_id": ledger_id,
                    "mpesa_payment_references": {"$ne": ref},
                },
                [
                    {"$set": {
                        "amount_paid": {"$add": [{"$ifNull": ["$amount_paid", 0]}, amt]},
                        "balance": {"$max": [
                            {"$subtract": [
                                {"$ifNull": ["$total_amount", {"$ifNull": ["$balance", 0]}]},
                                {"$add": [{"$ifNull": ["$amount_paid", 0]}, amt]},
                            ]},
                            0,
                        ]},
                        "status": {"$cond": [
                            {"$lte": [
                                {"$subtract": [
                                    {"$ifNull": ["$total_amount", {"$ifNull": ["$balance", 0]}]},
                                    {"$add": [{"$ifNull": ["$amount_paid", 0]}, amt]},
                                ]},
                                0,
                            ]},
                            "paid",
                            "open",
                        ]},
                        "mpesa_payment_references": {
                            "$concatArrays": [
                                {"$ifNull": ["$mpesa_payment_references", []]},
                                [ref],
                            ]
                        },
                        "updated_at": _now_iso(),
                    }},
                ],
                return_document=True,
            )

            if not updated:
                # A previous attempt may have updated the ledger but stopped
                # before writing history. Check the reference marker first.
                updated = db.credit_customers.find_one({
                    "_id": ledger_id,
                    "mpesa_payment_references": ref,
                })

            if not updated:
                raise RuntimeError(
                    f"Credit ledger missing or settlement not applied: {ledger_id}"
                )

            history_exists = db.credit_payments_history.find_one({"reference": ref})
            if not history_exists:
                db.credit_payments_history.insert_one({
                    "_id": str(uuid.uuid4()),
                    "credit_id": ledger_id,
                    "ledger_id": ledger_id,
                    "shop_id": updated.get("shop_id"),
                    "amount": amt,
                    "method": "mpesa",
                    "type": "credit_payment",
                    "reference": ref,
                    "created_at": _now_iso(),
                })

            logger.info(
                "credit ledger=%s settled via M-Pesa ref=%s",
                ledger_id,
                ref,
            )

        # Finalize only after the side effects have completed.
        finalized = db.payments.update_one(
            {
                "reference": ref,
                "provider": "mpesa",
                "status": "pending",
                "mpesa_callback_state": "processing",
            },
            {
                "$set": {
                    "status": status,
                    "result_code": result_code,
                    "result_desc": cb.get("ResultDesc"),
                    "callback_at": _now_iso(),
                    "callback_payload": payload,
                    "mpesa_callback_state": "completed",
                },
                "$unset": {"mpesa_callback_lease_until": ""},
            },
        )

        if not finalized.matched_count:
            logger.warning("M-Pesa callback claim lost before finalization: %s", ref)

    except Exception:
        # Leave the processing lease in place. Daraja retries, or a later
        # callback after lease expiry, can resume the settlement.
        logger.exception("M-Pesa settlement failed; retry may recover ref=%s", ref)

    logger.info(
        "mpesa callback ref=%s status=%s order=%s",
        ref,
        status,
        record.get("order_id"),
    )
    return {"ResultCode": 0, "ResultDesc": "Accepted"}


# ─────────────────────────────────────────────────────────────────
# LIST PAYMENTS
# ─────────────────────────────────────────────────────────────────
@router.get("/list")
def list_payments(user=Depends(require_roles("owner", "admin", "partner"))):
    db = get_db()
    if user["role"] in {"owner", "partner"}:
        shop_ids = [s["_id"] for s in db.shops.find({"owner_id": user["_id"]}, {"_id": 1})]
        q = {"shop_id": {"$in": shop_ids}}
    else:
        q = {}
    return list(db.payments.find(q).sort("created_at", -1).limit(100))
