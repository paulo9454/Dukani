from __future__ import annotations

from backend.db.mongo import get_db


def _claim_inventory_resolution(db, order_id: str, resolution: str):
    """Atomically choose one permanent inventory outcome for an order."""
    order = db.orders.find_one({"_id": order_id})
    if not order:
        return None

    # Only orders that actually reserved inventory may resolve that reservation.
    if order.get("stock_reserved") is not True:
        return None

    payment_status = order.get("payment_status")
    if resolution == "restored" and payment_status in {"success", "confirmed"}:
        return None
    if resolution == "committed" and payment_status not in {"success", "confirmed"}:
        return None

    if resolution == "restored":
        if order.get("reservation_committed"):
            return None
    elif resolution == "committed":
        if order.get("stock_restored"):
            return None

    existing = order.get("inventory_resolution")
    if existing and existing != resolution:
        return None

    result = db.orders.update_one(
        {
            "_id": order_id,
            "$or": [
                {"inventory_resolution": {"$exists": False}},
                {"inventory_resolution": resolution},
            ],
        },
        {"$set": {"inventory_resolution": resolution}},
    )

    if result.matched_count:
        return order

    current = db.orders.find_one({"_id": order_id})
    if current and current.get("inventory_resolution") == resolution:
        return current

    return None


def _apply_product_adjustment(db, query, increments, operation_id: str) -> bool:
    """Apply one product adjustment once, atomically with its marker."""
    guarded_query = {
        **query,
        "inventory_operation_ids": {"$ne": operation_id},
    }

    result = db.products.update_one(
        guarded_query,
        {
            "$inc": increments,
            "$addToSet": {"inventory_operation_ids": operation_id},
        },
    )

    if result.matched_count:
        return True

    product = db.products.find_one(query)
    return bool(
        product
        and operation_id in (product.get("inventory_operation_ids") or [])
    )


def _process_order_inventory(order_id: str, resolution: str) -> bool:
    db = get_db()
    order = db.orders.find_one({"_id": order_id})
    if not order:
        return False

    completed_flag = (
        "stock_restored" if resolution == "restored"
        else "reservation_committed"
    )

    if order.get(completed_flag):
        return order.get("inventory_resolution") == resolution

    order = _claim_inventory_resolution(db, order_id, resolution)
    if not order:
        return False

    shop_id = order.get("shop_id")

    for index, item in enumerate(order.get("items", []) or []):
        qty = int(item.get("quantity") or item.get("qty") or 0)
        if qty <= 0:
            continue

        product_id = item.get("product_id")
        if not product_id:
            return False

        operation_id = f"{order_id}:{resolution}:{index}"
        query = {"_id": product_id, "shop_id": shop_id}

        if item.get("unit_label") and item.get("unit_quantity"):
            amount = float(item["unit_quantity"]) * qty
            increments = (
                {"base_stock_quantity": amount, "reserved_base": -amount}
                if resolution == "restored"
                else {"reserved_base": -amount}
            )

        elif item.get("variant_name"):
            query["variants.name"] = item["variant_name"]
            increments = (
                {"variants.$.stock": qty, "variants.$.reserved": -qty}
                if resolution == "restored"
                else {"variants.$.reserved": -qty}
            )

        else:
            increments = (
                {"stock": qty, "reserved": -qty}
                if resolution == "restored"
                else {"reserved": -qty}
            )

        if not _apply_product_adjustment(
            db, query, increments, operation_id
        ):
            return False

    completed = db.orders.update_one(
        {
            "_id": order_id,
            "inventory_resolution": resolution,
        },
        {"$set": {completed_flag: True}},
    )

    if not completed.matched_count:
        return False

    verified = db.orders.find_one(
        {
            "_id": order_id,
            "inventory_resolution": resolution,
            completed_flag: True,
        }
    )
    return verified is not None


def restore_order_stock(order_id: str) -> bool:
    """Restore reserved stock once for a cancelled or failed order."""
    return _process_order_inventory(order_id, "restored")


def commit_order_reservation(order_id: str) -> bool:
    """Clear reserved counters once after successful payment."""
    return _process_order_inventory(order_id, "committed")
