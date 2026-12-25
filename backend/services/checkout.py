from fastapi import HTTPException
from backend.db.mongo import get_db
from backend.services.payment_verifier import verify_payment
from backend.services.customer_accounts import apply_credit_sale_to_account
from backend.services.receipt import build_receipt
from backend.services.audit import audit_log
from backend.services.subscription_service import get_subscription
from backend.services.inventory import (
    commit_order_reservation,
    restore_order_stock,
)
from datetime import datetime, timezone
import uuid
import math


# =========================
# UTILS
# =========================
def now():
    return datetime.now(timezone.utc).isoformat()


def round2(v: float) -> float:
    return round(float(v), 2)


def _build_walkin_mill_card_redemption(
    shop: dict | None,
    sale_total: float,
    payment_meta: dict | None,
    operator: dict,
) -> dict:
    """Validate and calculate a walk-in Mill Card POS redemption."""

    if not shop or shop.get("mill_cards_enabled") is not True:
        raise HTTPException(
            status_code=403,
            detail="Mill Card redemption is not enabled for this shop.",
        )

    meta = payment_meta or {}
    card_count = meta.get("mill_card_count")

    if (
        isinstance(card_count, bool)
        or not isinstance(card_count, int)
        or card_count <= 0
    ):
        raise HTTPException(
            status_code=400,
            detail="Enter a valid positive number of Mill Cards.",
        )

    try:
        card_value = float(shop.get("mill_card_value", 60))
    except (TypeError, ValueError, OverflowError):
        raise HTTPException(
            status_code=400,
            detail="Shop Mill Card value is invalid.",
        )

    if not math.isfinite(card_value) or card_value <= 0:
        raise HTTPException(
            status_code=400,
            detail="Shop Mill Card value must be greater than zero.",
        )

    sale_total = round2(sale_total)
    card_total = round2(card_count * card_value)
    cash_change = round2(max(card_total - sale_total, 0))
    shortfall = round2(max(sale_total - card_total, 0))

    shortfall_method = None
    mpesa_phone = None
    cash_shortfall_received = None
    cash_shortfall_change = 0

    if shortfall > 0:
        shortfall_method = meta.get("shortfall_method")

        if shortfall_method not in {"cash", "mpesa"}:
            raise HTTPException(
                status_code=400,
                detail="Choose cash or M-Pesa to pay the remaining balance.",
            )

        if shortfall_method == "cash":
            raw_cash_received = meta.get("cash_received")

            if isinstance(raw_cash_received, bool) or raw_cash_received is None:
                raise HTTPException(
                    status_code=400,
                    detail="Enter the cash received for the remaining balance.",
                )

            try:
                cash_shortfall_received = float(raw_cash_received)
            except (TypeError, ValueError, OverflowError):
                raise HTTPException(
                    status_code=400,
                    detail="Enter a valid cash amount.",
                )

            if (
                not math.isfinite(cash_shortfall_received)
                or cash_shortfall_received < shortfall
            ):
                raise HTTPException(
                    status_code=400,
                    detail="Cash received cannot be less than the remaining balance.",
                )

            cash_shortfall_received = round2(cash_shortfall_received)
            cash_shortfall_change = round2(
                cash_shortfall_received - shortfall
            )

        if shortfall_method == "mpesa":
            mpesa_phone = (
                meta.get("phone_number") or meta.get("phone") or ""
            ).strip()

            if not mpesa_phone:
                raise HTTPException(
                    status_code=400,
                    detail="Phone number is required for the M-Pesa balance.",
                )

    return {
        "card_count": card_count,
        "card_value": round2(card_value),
        "card_total": card_total,
        "sale_total": sale_total,
        "cash_change": cash_change,
        "shortfall": shortfall,
        "shortfall_method": shortfall_method,
        "cash_shortfall_received": cash_shortfall_received,
        "cash_shortfall_change": cash_shortfall_change,
        "mpesa_phone": mpesa_phone,
        "redeemed_by": operator["_id"],
        "redeemed_at": now(),
    }



# =========================
# SHOP RULE
# =========================
def shop_online_enabled(shop_id: str) -> bool:
    db = get_db()
    try:
        sub = get_subscription(db, shop_id)
        return bool(sub["features"]["online"])
    except HTTPException:
        return False


# =========================
# IDEMPOTENCY
# =========================
def ensure_idempotency(scope: dict, key: str):
    db = get_db()
    record = db.idempotency_keys.find_one({"scope": scope, "key": key})
    if not record:
        return None
    return db.orders.find_one({"_id": record["order_id"]})


def remember_idempotency(scope: dict, key: str, order_id: str):
    db = get_db()
    db.idempotency_keys.update_one(
        {"scope": scope, "key": key},
        {"$set": {"scope": scope, "key": key, "order_id": order_id}},
        upsert=True,
    )


# =========================
# STOCK RESERVATION
# =========================
def _normalize_amount(amount, unit):
    """Convert a (number, unit) pair to base unit (g or ml).

    We always store base_stock_quantity in the smallest unit (g for mass,
    ml for volume). The conversion never loses precision because all of
    the supported units divide cleanly.
    """
    amount = float(amount or 0)
    if unit in ("g", "ml"):
        return amount
    if unit in ("kg", "litre", "l"):
        return amount * 1000.0
    return amount


def reserve_stock(db, product_id: str, shop_id: str, item: dict | int):
    """Atomic reservation for ALL three product types.

    Returns a dict: {product, unit_price, qty, unit_label?, unit_quantity?,
    variant_name?, variant_index?}. Raises HTTPException(400) when the
    requested quantity exceeds available stock — the atomic mongo update
    is the source of truth, never a read-then-write check.

    For backward compatibility a plain int can still be passed for `item`
    (legacy POS callers).
    """
    if isinstance(item, int):
        item = {"qty": item}

    qty = int(item.get("qty") or 0)
    if qty <= 0:
        raise HTTPException(400, "Quantity must be > 0")

    product = db.products.find_one({"_id": product_id, "shop_id": shop_id})
    if not product:
        raise HTTPException(404, "Product not found")

    ptype = product.get("product_type") or "standard"

    # ── 🛒 STANDARD ────────────────────────────────────────────────
    if ptype == "standard":
        updated = db.products.update_one(
            {"_id": product_id, "shop_id": shop_id, "stock": {"$gte": qty}},
            {"$inc": {"stock": -qty, "reserved": qty}},
        )
        if updated.modified_count == 0:
            available = int(product.get("stock") or 0)
            unit = product.get("unit_type") or "in stock"
            if available <= 0:
                msg = f"{product.get('name')} is sold out"
            else:
                msg = f"Only {available} {unit} of {product.get('name')} left"
            raise HTTPException(400, msg)
        return {
            "product": product,
            "unit_price": float(product.get("price", 0)),
            "qty": qty,
        }

    # ── ⚖️  UNIT-BASED (sugar / oil / soap by weight or volume) ──
    if ptype == "unit_based":
        label = (item.get("unit_label") or "").strip()
        if not label:
            raise HTTPException(400, f"{product.get('name')}: pick a selling unit")
        match = next(
            (u for u in (product.get("selling_units") or []) if u.get("label") == label),
            None,
        )
        if not match:
            raise HTTPException(400, f"{product.get('name')}: unit '{label}' not found")
        unit_qty = float(match.get("quantity") or 0)
        if unit_qty <= 0:
            raise HTTPException(400, f"{product.get('name')}: invalid unit '{label}'")
        needed = unit_qty * qty
        unit_price = float(match.get("price") or 0)

        updated = db.products.update_one(
            {
                "_id": product_id,
                "shop_id": shop_id,
                "base_stock_quantity": {"$gte": needed},
            },
            {"$inc": {"base_stock_quantity": -needed, "reserved_base": needed}},
        )
        if updated.modified_count == 0:
            remaining = float(product.get("base_stock_quantity") or 0)
            base_unit = product.get("base_unit") or ""
            packs = int(remaining // unit_qty) if unit_qty else 0
            if packs <= 0:
                msg = f"{product.get('name')} ({label}) is sold out"
            else:
                msg = f"Only {packs} × {label} of {product.get('name')} remaining"
                if base_unit in ("g", "kg") and remaining > 0:
                    msg += f" ({remaining/1000:.2f} kg in stock)"
                elif base_unit in ("ml", "l", "litre") and remaining > 0:
                    msg += f" ({remaining/1000:.2f} L in stock)"
            raise HTTPException(400, msg)
        return {
            "product": product,
            "unit_price": unit_price,
            "qty": qty,
            "unit_label": label,
            "unit_quantity": unit_qty,
        }

    # ── 👕 VARIANT (clothes / shoes / diaper sizes) ───────────────
    if ptype == "variant":
        variant_name = (item.get("variant_name") or "").strip()
        if not variant_name:
            raise HTTPException(400, f"{product.get('name')}: pick a variant")
        variants = product.get("variants") or []
        variant_index = next(
            (idx for idx, v in enumerate(variants) if v.get("name") == variant_name),
            None,
        )
        if variant_index is None:
            raise HTTPException(400, f"{product.get('name')}: variant '{variant_name}' not found")
        variant = variants[variant_index]
        unit_price = float(variant.get("price") or product.get("price") or 0)

        # Atomically decrement only when that specific variant has stock.
        updated = db.products.update_one(
            {
                "_id": product_id,
                "shop_id": shop_id,
                "variants": {
                    "$elemMatch": {"name": variant_name, "stock": {"$gte": qty}}
                },
            },
            {"$inc": {"variants.$.stock": -qty, "variants.$.reserved": qty}},
        )
        if updated.modified_count == 0:
            available = int(variant.get("stock") or 0)
            if available <= 0:
                msg = f"{product.get('name')} ({variant_name}) is sold out"
            else:
                msg = f"Only {available} of {product.get('name')} ({variant_name}) left"
            raise HTTPException(400, msg)
        return {
            "product": product,
            "variant": variant,
            "unit_price": unit_price,
            "qty": qty,
            "variant_name": variant_name,
            "variant_index": variant_index,
        }

    raise HTTPException(400, f"Unknown product_type {ptype!r}")


def rollback_stock_reservations(db, shop_id: str, reservations: list):
    """Release reservations made by a checkout that was not saved.

    Process in reverse order. Each entry is the result returned by
    reserve_stock(), so standard, unit-based and variant products
    can be reversed using their original reservation details.
    """
    errors = []

    for reservation in reversed(reservations):
        try:
            product = reservation["product"]
            product_id = product["_id"]
            qty = int(reservation["qty"])

            if reservation.get("unit_label"):
                amount = float(reservation["unit_quantity"]) * qty
                result = db.products.update_one(
                    {"_id": product_id, "shop_id": shop_id},
                    {
                        "$inc": {
                            "base_stock_quantity": amount,
                            "reserved_base": -amount,
                        }
                    },
                )

            elif reservation.get("variant_name"):
                result = db.products.update_one(
                    {
                        "_id": product_id,
                        "shop_id": shop_id,
                        "variants.name": reservation["variant_name"],
                    },
                    {
                        "$inc": {
                            "variants.$.stock": qty,
                            "variants.$.reserved": -qty,
                        }
                    },
                )

            else:
                result = db.products.update_one(
                    {"_id": product_id, "shop_id": shop_id},
                    {
                        "$inc": {
                            "stock": qty,
                            "reserved": -qty,
                        }
                    },
                )

            if not result.matched_count:
                errors.append(str(product_id))

        except Exception as exc:
            errors.append(str(exc))

    if errors:
        raise RuntimeError(
            "Some checkout stock reservations could not be restored: "
            + "; ".join(errors)
        )


# =========================
# CUSTOMER CHECKOUT
# =========================
def checkout_customer(
    user: dict,
    payment_provider: str,
    idempotency_key: str,
    payment_method: str = "card",
    payment_meta: dict | None = None,
):
    db = get_db()
    scope = {"customer_id": user["_id"], "flow": "customer_checkout"}

    if existing := ensure_idempotency(scope, idempotency_key):
        return existing

    cart = db.carts.find_one({"customer_id": user["_id"]})
    if not cart or not cart.get("items"):
        raise HTTPException(400, "Cart is empty")

    shop_id = cart["items"][0]["shop_id"]

    if not shop_online_enabled(shop_id):
        raise HTTPException(403, "Shop blocked")

    total = 0
    items = []

    reservations = []
    try:
        for i in cart["items"]:
            res = reserve_stock(db, i["product_id"], shop_id, i)
            reservations.append(res)
            product = res["product"]
            price = res["unit_price"]
            qty_i = res["qty"]
            subtotal = price * qty_i
            total += subtotal

            line = {
                "product_id": product["_id"],
                "name": product.get("name"),
                "qty": qty_i,
                "price": price,
                "subtotal": subtotal,
            }
            if "unit_label" in res:
                line["unit_label"] = res["unit_label"]
                line["unit_quantity"] = res["unit_quantity"]
            if "variant_name" in res:
                line["variant_name"] = res["variant_name"]
            items.append(line)

        verification = verify_payment(payment_method, total, payment_meta)
        payment_status = verification["status"]
    except Exception:
        try:
            rollback_stock_reservations(db, shop_id, reservations)
        except Exception as rollback_error:
            raise RuntimeError("Customer checkout failed and stock rollback also failed.") from rollback_error
        raise

    status = "paid" if payment_status == "confirmed" else "created"

    order_id = str(uuid.uuid4())

    order = {
        "_id": order_id,
        "customer_id": user["_id"],
        "shop_id": shop_id,
        "items": items,
        "total": round2(total),
        "status": status,
        "payment_status": payment_status,
        "stock_reserved": True,
        "stock_restored": False,
        "reservation_committed": False,
        "payment_method": payment_method,
        "created_at": now(),
    }

    db.orders.insert_one(order)
    if payment_status == "confirmed":
        commit_order_reservation(order_id)
    remember_idempotency(scope, idempotency_key, order_id)

    shop = db.shops.find_one({"_id": shop_id})
    receipt = build_receipt(order, shop, operator=None)

    return {**order, "receipt": receipt}


# =========================
# POS CHECKOUT
# =========================
def checkout_pos(
    operator: dict,
    shop_id: str,
    items: list,
    payment_provider: str,
    idempotency_key: str,
    payment_method: str = "cash",
    discount: float = 0.0,
    tax_percent: float = 0.0,
    payment_meta: dict | None = None,
    order_source: str = "physical",
):
    db = get_db()

    credit_customer_id = None
    if payment_method == "credit":
        credit_customer_id = (payment_meta or {}).get("credit_customer_id")
        if not credit_customer_id:
            raise HTTPException(400, "Customer account is required for credit checkout")
        account = db.credit_customers.find_one({"_id": credit_customer_id, "shop_id": shop_id}, {"_id": 1})
        if not account:
            raise HTTPException(404, "Customer account not found for this shop")

        shop = db.shops.find_one({"_id": shop_id})
        mill_cards_enabled = (
            shop is not None and shop.get("mill_cards_enabled") is True
        )

    scope = {
        "shop_id": shop_id,
        "operator_id": operator["_id"],
        "flow": "pos_checkout",
    }

    if existing := ensure_idempotency(scope, idempotency_key):
        return {
            "receipt_number": existing.get("receipt_number"),
            "order_id": existing["_id"],
            "cashier": {
                "id": existing.get("created_by"),
                "name": operator.get("email", "POS User"),
            },
            "items": existing.get("items", []),
            "subtotal": existing.get("subtotal", 0),
            "tax": existing.get("tax", 0),
            "discount": existing.get("discount", 0),
            "total": existing.get("total", 0),
            "profit": existing.get("profit", 0),
            "payment_status": existing.get("payment_status"),
            "status": existing.get("status"),
            "customer_account": existing.get("customer_account"),
            "mill_card_redemption": existing.get("mill_card_redemption"),
            "mpesa_due": existing.get("mpesa_due"),
            "payment_provider": existing.get("payment_provider"),
        }

    total_base = 0
    total_profit = 0
    order_items = []

    reservations = []
    try:
        for i in items:
            res = reserve_stock(db, i["product_id"], shop_id, i)
            reservations.append(res)
            product = res["product"]
            qty = res["qty"]
            price_mode = i.get("price_mode", "retail")
            unit_label = res.get("unit_label")
            variant_name = res.get("variant_name")

            if variant_name:
                buying_price = float(
                    (res.get("variant") or {}).get(
                        "buying_price",
                        product.get("buying_price", 0),
                    )
                )
            else:
                buying_price = float(product.get("buying_price", 0))

            unit_quantity = float(res.get("unit_quantity") or 0)
            if unit_label and unit_quantity > 0:
                base_unit = product.get("base_unit")
                normalized_unit_qty = _normalize_amount(unit_quantity, base_unit)
                cost_total = buying_price * ((normalized_unit_qty * qty) / 1000.0)
            else:
                cost_total = buying_price * qty

            if unit_label or variant_name:
                # For unit-based & variant products the resolved unit_price
                # already accounts for the chosen size — wholesale toggle
                # doesn't apply to those (yet).
                selling_price = res["unit_price"]
            elif price_mode == "wholesale":
                selling_price = float(product.get("wholesale_price", product.get("price", 0)))
            else:
                selling_price = float(product.get("price", 0))

            subtotal = selling_price * qty
            profit = subtotal - cost_total

            total_base += subtotal
            total_profit += profit

            # Re-read product for low-stock notification context.
            updated_product = db.products.find_one({"_id": product["_id"]})
            ptype = product.get("product_type") or "standard"
            if ptype == "standard":
                stock_left = updated_product.get("stock", 0)
            elif ptype == "unit_based":
                stock_left = updated_product.get("base_stock_quantity", 0)
            else:  # variant
                stock_left = next(
                    (v.get("stock", 0) for v in (updated_product.get("variants") or [])
                     if v.get("name") == variant_name),
                    0,
                )
            threshold = product.get("low_stock_threshold", 5)

            if stock_left <= threshold:
                db.notifications.insert_one({
                    "_id": str(uuid.uuid4()),
                    "type": "LOW_STOCK",
                    "shop_id": shop_id,
                    "product_id": product["_id"],
                    "message": f"{product.get('name')}{' ('+variant_name+')' if variant_name else ''} low stock",
                    "read": False,
                    "created_at": now(),
                })

            line = {
                "product_id": product["_id"],
                "name": product.get("name"),
                "qty": qty,
                "unit_type": product.get("unit_type", "piece"),
                "buying_price": buying_price,
                "selling_price": selling_price,
                "price_mode": price_mode,
                "subtotal": subtotal,
                "profit": profit,
            }
            if unit_label:
                line["unit_label"] = unit_label
                line["unit_quantity"] = res.get("unit_quantity")
            if variant_name:
                line["variant_name"] = variant_name
            order_items.append(line)



        tax = (tax_percent / 100) * total_base
        total = max(total_base + tax - discount, 0)

        mill_card_redemption = None
        mpesa_due = None
        settlement_provider = None

        if payment_method == "mill_card":
            shop = db.shops.find_one({"_id": shop_id})

            mill_card_redemption = _build_walkin_mill_card_redemption(
                shop=shop,
                sale_total=total,
                payment_meta=payment_meta,
                operator=operator,
            )

            shortfall = mill_card_redemption["shortfall"]

            if shortfall > 0 and mill_card_redemption["shortfall_method"] == "mpesa":
                mpesa_due = shortfall
                settlement_provider = "mpesa"
                verification = verify_payment("mpesa", shortfall, payment_meta)
            else:
                verification = verify_payment("cash", total, payment_meta)

        else:
            verification = verify_payment(payment_method, total, payment_meta)

        payment_status = verification["status"]




    except Exception:
        try:
            rollback_stock_reservations(db, shop_id, reservations)
        except Exception as rollback_error:
            raise RuntimeError("POS checkout failed and stock rollback also failed.") from rollback_error
        raise

    status = "paid" if payment_status == "confirmed" else "created"

    order_id = str(uuid.uuid4())
    receipt_number = str(uuid.uuid4())[:8]

    order = {
        "_id": order_id,
        "receipt_number": receipt_number,
        "shop_id": shop_id,
        "items": order_items,
        "subtotal": round2(total_base),
        "tax": round2(tax),
        "discount": round2(discount),
        "total": round2(total),
        "profit": round2(total_profit),
        "status": status,
        "payment_status": payment_status,
        "mill_card_redemption": mill_card_redemption,
        "mpesa_due": mpesa_due,
        "payment_provider": settlement_provider,
        "stock_reserved": True,
        "stock_restored": False,
        "reservation_committed": False,
        "payment_method": payment_method,
        "created_by": operator["_id"],
        "created_at": now(),
        "order_source": order_source,
    }

    if mill_card_redemption is not None:
        order["mill_card_redemption"] = mill_card_redemption

    if mpesa_due is not None:
        order["mpesa_due"] = mpesa_due

    if settlement_provider is not None:
        order["payment_provider"] = settlement_provider

    db.orders.insert_one(order)
    if payment_status == "confirmed":
        commit_order_reservation(order_id)

    customer_account_result = None
    if payment_method == "credit":
        try:
            customer_account_result = apply_credit_sale_to_account(
                db,
                credit_customer_id,
                round2(total),
                order_id,
                user_id=operator["_id"],
                mill_cards_enabled=mill_cards_enabled,
            )
        except Exception as account_error:
            # Record failure before restoring stock.
            failure_update = db.orders.update_one(
                {
                    "_id": order_id,
                    "payment_status": "pending",
                    "reservation_committed": {"$ne": True},
                    "inventory_resolution": {"$exists": False},
                },
                {
                    "$set": {
                        "credit_customer_id": credit_customer_id,
                        "payment_status": "failed",
                        "status": "cancelled",
                        "status_updated_at": now(),
                        "checkout_failure": {
                            "stage": "customer_account_application",
                            "error_type": type(account_error).__name__,
                            "occurred_at": now(),
                        },
                    }
                },
            )

            if not failure_update.matched_count:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "Credit checkout failed, but the order state changed "
                        f"before recovery. Order ID: {order_id}. "
                        "Check the order and inventory before retrying."
                    ),
                ) from account_error

            try:
                stock_restored = restore_order_stock(order_id)
            except Exception as restore_error:
                raise HTTPException(
                    status_code=500,
                    detail=(
                        "Credit checkout failed and stock restoration needs "
                        f"attention. Order ID: {order_id}. "
                        f"Restoration error: {type(restore_error).__name__}"
                    ),
                ) from account_error

            if not stock_restored:
                raise HTTPException(
                    status_code=500,
                    detail=(
                        "Credit checkout failed and stock restoration is "
                        f"incomplete. Order ID: {order_id}. "
                        "Resolve the inventory issue before retrying."
                    ),
                ) from account_error

            raise

        db.orders.update_one(
            {"_id": order_id},
            {"$set": {
                "credit_customer_id": credit_customer_id,
                "customer_account": customer_account_result,
            }},
        )
        order["credit_customer_id"] = credit_customer_id
        order["customer_account"] = customer_account_result

    remember_idempotency(scope, idempotency_key, order_id)

    audit_log(
        "pos_checkout",
        actor_id=operator["_id"],
        metadata={
            "order_id": order_id,
            "profit": total_profit,
        },
    )

    return {
        "receipt_number": receipt_number,
        "order_id": order_id,
        "cashier": {
            "id": operator["_id"],
            "name": operator.get("email", "POS User"),
        },
        "items": order_items,
        "subtotal": round2(total_base),
        "tax": round2(tax),
        "discount": round2(discount),
        "total": round2(total),
        "profit": round2(total_profit),
        "payment_status": payment_status,
        "mill_card_redemption": mill_card_redemption,
        "mpesa_due": mpesa_due,
        "payment_provider": settlement_provider,
        "status": status,
        "customer_account": customer_account_result,
    }
