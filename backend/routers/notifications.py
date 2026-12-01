from fastapi import APIRouter, Depends, HTTPException
from backend.core.deps import require_roles, get_assigned_shop_ids
from backend.db.mongo import get_db
from backend.services.stock_analyzer import analyze_stock_alerts

router = APIRouter(prefix="/api/notifications", tags=["notifications"])


@router.get("")
def list_notifications(
    user=Depends(require_roles("owner", "admin", "partner")),
):
    db = get_db()

    if user["role"] == "admin":
        query = {}
    else:
        shop_ids = [
            shop["_id"]
            for shop in db.shops.find(
                {"owner_id": user["_id"]},
                {"_id": 1},
            )
        ]
        if not shop_ids:
            return []
        query = {"shop_id": {"$in": shop_ids}}

    return list(
        db.notifications.find(query).sort("created_at", -1).limit(200)
    )


@router.post("/{notification_id}/read")
def mark_notification_read(
    notification_id: str,
    user=Depends(require_roles("owner", "admin", "partner")),
):
    db = get_db()

    query = {"_id": notification_id}

    if user["role"] != "admin":
        shop_ids = [
            shop["_id"]
            for shop in db.shops.find(
                {"owner_id": user["_id"]},
                {"_id": 1},
            )
        ]
        if not shop_ids:
            raise HTTPException(status_code=404, detail="Notification not found")
        query["shop_id"] = {"$in": shop_ids}

    result = db.notifications.update_one(
        query,
        {"$set": {"read": True}},
    )

    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Notification not found")

    return {"message": "Notification marked as read"}


@router.get("/stock")
def stock_notifications(
    user=Depends(require_roles("owner", "admin", "partner", "shopkeeper")),
):
    if user["role"] == "admin":
        return analyze_stock_alerts()

    if user["role"] == "shopkeeper":
        shop_ids = get_assigned_shop_ids(user["_id"])
    else:
        db = get_db()
        shop_ids = [
            shop["_id"]
            for shop in db.shops.find(
                {"owner_id": user["_id"]},
                {"_id": 1},
            )
        ]

    return analyze_stock_alerts(shop_ids)
