from fastapi import APIRouter, Depends, HTTPException
from backend.core.deps import require_roles
from backend.db.mongo import get_db
from datetime import datetime, timezone
import uuid
from backend.services.audit import audit_log

router = APIRouter(prefix="/api/suppliers", tags=["suppliers"])


@router.post("")
def create_supplier(payload: dict, user=Depends(require_roles("owner"))):
    db = get_db()
    name = str(payload.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Supplier name is required")

    now = datetime.now(timezone.utc).isoformat()
    doc = {
        "_id": str(uuid.uuid4()),
        "name": name,
        "owner_id": user["_id"],
        "contact": payload.get("contact"),
        "email": payload.get("email") or payload.get("contact"),
        "phone": payload.get("phone"),
        "notifications_enabled": payload.get("notifications_enabled", True),
        "email_enabled": payload.get("email_enabled", True),
        "sms_enabled": payload.get("sms_enabled", True),
        "product_ids": payload.get("product_ids", []),
        "history": [{"event": "created", "at": now}],
    }
    db.suppliers.insert_one(doc)
    audit_log("supplier_create", actor_id=user["_id"], metadata={"supplier_id": doc["_id"]})
    return doc


@router.put("/{supplier_id}")
def update_supplier(supplier_id: str, payload: dict, user=Depends(require_roles("owner"))):
    db = get_db()
    supplier = db.suppliers.find_one({"_id": supplier_id, "owner_id": user["_id"]})
    if not supplier:
        raise HTTPException(status_code=404, detail="Supplier not found")

    allowed_fields = {
        "name", "contact", "email", "phone",
        "notifications_enabled", "email_enabled", "sms_enabled",
    }
    updates = {key: value for key, value in payload.items() if key in allowed_fields}

    if "name" in updates:
        updates["name"] = str(updates["name"] or "").strip()
        if not updates["name"]:
            raise HTTPException(status_code=400, detail="Supplier name cannot be empty")

    for key in ("notifications_enabled", "email_enabled", "sms_enabled"):
        if key in updates and not isinstance(updates[key], bool):
            raise HTTPException(status_code=400, detail=f"{key} must be true or false")

    if not updates:
        raise HTTPException(status_code=400, detail="No valid supplier fields provided")

    now = datetime.now(timezone.utc).isoformat()
    history = supplier.get("history", []) + [{
        "event": "updated",
        "fields": sorted(updates.keys()),
        "at": now,
    }]
    updates["history"] = history

    db.suppliers.update_one({"_id": supplier_id, "owner_id": user["_id"]}, {"$set": updates})
    audit_log(
        "supplier_update",
        actor_id=user["_id"],
        metadata={"supplier_id": supplier_id, "fields": sorted(k for k in updates if k != "history")},
    )
    return db.suppliers.find_one({"_id": supplier_id, "owner_id": user["_id"]})


@router.put("/{supplier_id}/link-product/{product_id}")
def link_supplier_product(supplier_id: str, product_id: str, user=Depends(require_roles("owner"))):
    db = get_db()
    supplier = db.suppliers.find_one({"_id": supplier_id, "owner_id": user["_id"]})
    if not supplier:
        raise HTTPException(status_code=404, detail="Supplier not found")

    product = db.products.find_one({"_id": product_id})
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")

    shop = db.shops.find_one({
        "_id": product.get("shop_id"),
        "owner_id": user["_id"],
    })
    if not shop:
        raise HTTPException(status_code=403, detail="Product does not belong to your shop")

    ids = list(dict.fromkeys(supplier.get("product_ids", []) + [product_id]))
    now = datetime.now(timezone.utc).isoformat()
    history = supplier.get("history", []) + [{
        "event": "linked_product",
        "product_id": product_id,
        "at": now,
    }]
    db.suppliers.update_one(
        {"_id": supplier_id, "owner_id": user["_id"]},
        {"$set": {"product_ids": ids, "history": history}},
    )
    audit_log(
        "supplier_link_product",
        actor_id=user["_id"],
        metadata={"supplier_id": supplier_id, "product_id": product_id},
    )
    return db.suppliers.find_one({"_id": supplier_id, "owner_id": user["_id"]})


@router.get("")
def list_suppliers(user=Depends(require_roles("owner"))):
    db = get_db()
    return list(db.suppliers.find({"owner_id": user["_id"]}))
