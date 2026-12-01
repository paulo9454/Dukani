from datetime import datetime, timezone
import math
import uuid

from fastapi import APIRouter, Depends, HTTPException

from backend.core.deps import (
    require_roles,
    get_assigned_shop_ids,
    get_owned_shop_ids,
    assert_shop_access,
)
from backend.db.mongo import get_db
from backend.services.audit import audit_log

router = APIRouter(prefix="/api/damaged-stock", tags=["inventory"])


def _positive_number(value, field_name="qty"):
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=f"Invalid {field_name}")

    if not math.isfinite(number) or number <= 0:
        raise HTTPException(
            status_code=400,
            detail=f"{field_name} must be a finite number greater than zero",
        )
    return number


@router.post("")
def create_damage(
    payload: dict,
    user=Depends(require_roles("owner", "admin", "partner", "shopkeeper")),
):
    db = get_db()
    product_id = str(payload.get("product_id") or "").strip()
    if not product_id:
        raise HTTPException(status_code=400, detail="product_id is required")

    product = db.products.find_one({"_id": product_id})
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")

    assert_shop_access(user, product["shop_id"])

    product_type = product.get("product_type") or "standard"
    qty = _positive_number(payload.get("qty", 0))
    reason = str(payload.get("reason") or "unspecified").strip()[:250]

    update_query = {
        "_id": product_id,
        "shop_id": product["shop_id"],
    }
    update = None
    variant_name = None
    unit_label = None
    base_quantity = None

    if product_type == "standard":
        if not qty.is_integer():
            raise HTTPException(
                status_code=400,
                detail="Standard product damage quantity must be a whole number",
            )
        available = float(product.get("stock") or 0)
        if qty > available:
            raise HTTPException(status_code=400, detail="Insufficient stock")

        update_query["stock"] = {"$gte": qty}
        update = {"$inc": {"stock": -qty}}
        selling_price = float(product.get("price") or 0)
        buying_cost = float(product.get("buying_price") or selling_price)
        unit_price = selling_price
        unit_cost = buying_cost
        loss_value = round(qty * unit_cost, 2)

    elif product_type == "unit_based":
        unit_label = str(payload.get("unit_label") or "").strip()
        if not unit_label:
            raise HTTPException(
                status_code=400,
                detail="Select a selling unit for this product",
            )

        selling_unit = next(
            (
                item
                for item in (product.get("selling_units") or [])
                if item.get("label") == unit_label
            ),
            None,
        )
        if not selling_unit:
            raise HTTPException(status_code=400, detail="Selling unit not found")

        unit_quantity = _positive_number(
            selling_unit.get("quantity"), "selling unit quantity"
        )
        base_quantity = unit_quantity * qty
        available = float(product.get("base_stock_quantity") or 0)
        if base_quantity > available:
            raise HTTPException(status_code=400, detail="Insufficient stock")

        update_query["base_stock_quantity"] = {"$gte": base_quantity}
        update = {"$inc": {"base_stock_quantity": -base_quantity}}

        unit_price = float(selling_unit.get("price") or 0)
        buying_price_per_standard_unit = float(product.get("buying_price") or 0)
        unit_cost = buying_price_per_standard_unit * unit_quantity / 1000.0
        loss_value = round(
            buying_price_per_standard_unit * base_quantity / 1000.0, 2
        )

    elif product_type == "variant":
        variant_name = str(payload.get("variant_name") or "").strip()
        if not variant_name:
            raise HTTPException(
                status_code=400,
                detail="Select a product variant",
            )

        variant = next(
            (
                item
                for item in (product.get("variants") or [])
                if item.get("name") == variant_name
            ),
            None,
        )
        if not variant:
            raise HTTPException(status_code=404, detail="Variant not found")

        available = float(variant.get("stock") or 0)
        if qty > available:
            raise HTTPException(status_code=400, detail="Insufficient variant stock")

        variant_match = {"name": variant_name, "stock": {"$gte": qty}}
        update_query["variants"] = {"$elemMatch": variant_match}
        update = {"$inc": {"variants.$.stock": -qty}}

        unit_price = float(variant.get("price") or product.get("price") or 0)
        variant_buying_price = variant.get("buying_price")
        if variant_buying_price is None:
            variant_buying_price = product.get("buying_price")
        unit_cost = float(variant_buying_price or unit_price)
        loss_value = round(qty * unit_cost, 2)

    else:
        raise HTTPException(status_code=400, detail="Unsupported product type")

    result = db.products.update_one(update_query, update)
    if result.modified_count == 0:
        raise HTTPException(
            status_code=409,
            detail="Stock changed while recording damage. Refresh and try again.",
        )

    doc = {
        "_id": str(uuid.uuid4()),
        "product_id": product_id,
        "shop_id": product["shop_id"],
        "product_name": product.get("name", ""),
        "product_type": product_type,
        "qty": qty,
        "unit_price": unit_price,
        "unit_cost": round(unit_cost, 4),
        "loss_value": loss_value,
        "reason": reason,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "created_by": user["_id"],
    }

    if variant_name:
        doc["variant_name"] = variant_name
    if unit_label:
        doc["unit_label"] = unit_label
        doc["base_quantity"] = base_quantity
        doc["base_unit"] = product.get("base_unit")

    db.damaged_stock.insert_one(doc)
    audit_log(
        "damaged_stock",
        actor_id=user["_id"],
        metadata={
            "product_id": product_id,
            "qty": qty,
            "product_type": product_type,
            "loss_value": loss_value,
        },
    )
    return doc


@router.get("")
def list_damage(
    user=Depends(require_roles("owner", "admin", "partner", "shopkeeper")),
):
    db = get_db()
    role = user.get("role")

    if role == "shopkeeper":
        scope = {"shop_id": {"$in": get_assigned_shop_ids(user["_id"])}}
    elif role in {"owner", "partner"}:
        scope = {"shop_id": {"$in": get_owned_shop_ids(user["_id"])}}
    else:
        scope = {}

    return list(db.damaged_stock.find(scope))
