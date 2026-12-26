from fastapi import APIRouter, Depends, HTTPException, Body, UploadFile, File, Form
from starlette.concurrency import run_in_threadpool
from backend.core.deps import require_roles
from backend.db.mongo import get_db
from backend.services.subscription_service import get_subscription
from backend.services.trial_device import hash_trial_device_id
import os
import uuid
import secrets
from datetime import datetime, timedelta, timezone
from pymongo.errors import DuplicateKeyError
from urllib.parse import urlsplit

router = APIRouter(prefix="/api/owner", tags=["owner"])


def _is_owner_scope(user: dict, shop: dict) -> bool:
    if user["role"] == "admin":
        return True
    return shop.get("owner_id") == user["_id"]


def _normalize_id(doc: dict):
    if doc and "_id" in doc:
        doc["_id"] = str(doc["_id"])
    return doc


def check_shop_access(shop_id: str):
    """Deprecated — defer to the canonical implementation in pos.py.

    Kept as a thin re-export so any future caller stays in sync with the
    plan/trial semantics defined alongside checkout.
    """
    from backend.routers.pos import check_shop_access as _csa
    return _csa(shop_id)


@router.get("/shops")
def list_owner_shops(user=Depends(require_roles("owner", "admin", "partner"))):
    db = get_db()
    query = {"owner_id": user["_id"]} if user["role"] in {"owner", "partner"} else {}
    shops = list(db.shops.find(query))

    normalized = []
    for shop in shops:
        sub = get_subscription(db, shop["_id"])
        shop["subscription_plan"] = sub["plan"]
        shop["subscription_status"] = sub["status"]
        shop["online_enabled"] = bool(sub["features"]["online"])
        shop["is_online_enabled"] = bool(sub["features"]["online"])
        shop["pos_enabled"] = bool(sub["features"]["pos"])
        shop["subscription_days_left"] = sub["days_left"]
        shop["subscription_features"] = sub["features"]
        normalized.append(_normalize_id(shop))

    return normalized


@router.post("/shops")
def create_owner_shop(payload: dict = Body(...), user=Depends(require_roles("owner", "admin", "partner"))):
    from backend.services.slug import slugify, ensure_unique_slug

    db = get_db()
    name = (payload.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="name is required")

    owner_id = user["_id"]
    existing_shop_count = db.shops.count_documents({"owner_id": owner_id})

    shop_id = str(uuid.uuid4())
    slug = ensure_unique_slug(db, slugify(payload.get("slug") or name))
    now = datetime.utcnow()

    shop_doc = {
        "_id": shop_id,
        "name": name,
        "slug": slug,
        "owner_id": owner_id,
        "subscription_plan": "pos",
        "online_enabled": False,
        "is_online_enabled": False,
        "pos_enabled": False,
        "trial_start_at": None,
        "trial_end_at": None,
        "subscription_status": "inactive",
        "category": payload.get("category"),
        "latitude": payload.get("latitude"),
        "longitude": payload.get("longitude"),
        "address": payload.get("address"),
        "logo": payload.get("logo"),
        "description": payload.get("description"),
    }

    trial_eligible = False
    trial_granted = False
    device_hash = None
    claim_reserved = False
    owner_trial_marked = False

    if user.get("role") == "owner":
        if existing_shop_count > 0:
            # Existing shop owners cannot receive a new introductory trial.
            # Keep their existing subscriptions unchanged.
            db.users.update_one(
                {"_id": owner_id},
                {"$set": {
                    "trial_used": True,
                    "trial_legacy_blocked": True,
                }},
            )
        else:
            current_owner = db.users.find_one({
                "_id": owner_id,
                "role": "owner",
            })

            if current_owner and not current_owner.get("trial_used"):
                device_hash = hash_trial_device_id(payload.get("device_id"))
                stored_hash = current_owner.get("trial_device_hash")

                if stored_hash and not secrets.compare_digest(
                    stored_hash,
                    device_hash,
                ):
                    raise HTTPException(
                        status_code=409,
                        detail="This account is already linked to a different device.",
                    )

                if not stored_hash:
                    # Link legacy owners to the first device used to create a shop.
                    db.users.update_one(
                        {
                            "_id": owner_id,
                            "role": "owner",
                            "$or": [
                                {"trial_device_hash": {"$exists": False}},
                                {"trial_device_hash": None},
                            ],
                        },
                        {"$set": {"trial_device_hash": device_hash}},
                    )

                    current_owner = db.users.find_one({
                        "_id": owner_id,
                        "role": "owner",
                    })

                    if (
                        not current_owner
                        or current_owner.get("trial_device_hash") != device_hash
                    ):
                        raise HTTPException(
                            status_code=409,
                            detail="Device identification could not be linked to this account.",
                        )

                existing_claim = db.trial_device_claims.find_one({
                    "_id": device_hash,
                })

                if existing_claim:
                    raise HTTPException(
                        status_code=409,
                        detail="This device has already been used to claim a free trial.",
                    )

                trial_eligible = True

    try:
        # Reserve the device before creating the shop. MongoDB's unique _id
        # prevents two accounts from claiming the same device concurrently.
        if trial_eligible and device_hash:
            try:
                db.trial_device_claims.insert_one({
                    "_id": device_hash,
                    "owner_id": owner_id,
                    "shop_id": shop_id,
                    "claimed_at": now.isoformat(),
                })
                claim_reserved = True
            except DuplicateKeyError:
                raise HTTPException(
                    status_code=409,
                    detail="This device has already been used to claim a free trial.",
                )

        db.shops.insert_one(shop_doc)

        db.subscriptions.update_one(
            {"shop_id": shop_id},
            {"$set": {
                "shop_id": shop_id,
                "plan": "pos",
                "status": "inactive",
                "trial_start": None,
                "trial_end": None,
                "is_paid": False,
            }},
            upsert=True,
        )

        if claim_reserved:
            owner_claim = db.users.update_one(
                {
                    "_id": owner_id,
                    "role": "owner",
                    "trial_used": {"$ne": True},
                    "trial_device_hash": device_hash,
                },
                {"$set": {
                    "trial_used": True,
                    "trial_started_at": now.isoformat(),
                    "trial_shop_id": shop_id,
                }},
            )

            if owner_claim.modified_count != 1:
                raise HTTPException(
                    status_code=409,
                    detail="This account has already used or claimed its free trial.",
                )

            owner_trial_marked = True
            trial_granted = True

        if trial_granted:
            trial_end = now + timedelta(days=30)

            db.shops.update_one(
                {"_id": shop_id},
                {"$set": {
                    "subscription_plan": "trial",
                    "online_enabled": True,
                    "is_online_enabled": True,
                    "pos_enabled": True,
                    "trial_start_at": now.isoformat(),
                    "trial_end_at": trial_end.isoformat(),
                    "subscription_status": "trial",
                }},
            )

            db.subscriptions.update_one(
                {"shop_id": shop_id},
                {"$set": {
                    "plan": "trial",
                    "status": "trial",
                    "trial_start": now.isoformat(),
                    "trial_end": trial_end.isoformat(),
                    "is_paid": False,
                }},
            )

            shop_doc.update({
                "subscription_plan": "trial",
                "online_enabled": True,
                "is_online_enabled": True,
                "pos_enabled": True,
                "trial_start_at": now.isoformat(),
                "trial_end_at": trial_end.isoformat(),
                "subscription_status": "trial",
            })

            return {
                "message": "Shop created with 30-day free trial (POS + Online)",
                "shop": _normalize_id(shop_doc),
            }

        return {
            "message": "Shop created. An active subscription is required to use this shop.",
            "shop": _normalize_id(shop_doc),
        }

    except Exception:
        # Remove only records belonging to this newly generated shop.
        db.subscriptions.delete_one({"shop_id": shop_id})
        db.shops.delete_one({"_id": shop_id})

        if owner_trial_marked:
            db.users.update_one(
                {
                    "_id": owner_id,
                    "trial_shop_id": shop_id,
                },
                {"$unset": {
                    "trial_used": "",
                    "trial_started_at": "",
                    "trial_shop_id": "",
                }},
            )

        if claim_reserved:
            db.trial_device_claims.delete_one({
                "_id": device_hash,
                "owner_id": owner_id,
                "shop_id": shop_id,
            })

        raise



def _normalize_whatsapp_phone(value):
    """Normalize Kenyan and international WhatsApp numbers."""
    if value is None or not str(value).strip():
        return ""

    raw = str(value).strip()

    if (
        not all(ch.isdigit() or ch in "+ ().-" for ch in raw)
        or raw.count("+") > 1
        or ("+" in raw and not raw.startswith("+"))
    ):
        raise HTTPException(
            status_code=400,
            detail="Enter a valid WhatsApp number, e.g. 0712345678 or +254712345678.",
        )

    digits = "".join(ch for ch in raw if ch.isdigit())

    if raw.startswith("+") and 10 <= len(digits) <= 15:
        return "+" + digits
    if digits.startswith("0") and len(digits) == 10:
        return "+254" + digits[1:]
    if digits.startswith("254") and len(digits) == 12:
        return "+" + digits

    raise HTTPException(
        status_code=400,
        detail="Enter a valid WhatsApp number, e.g. 0712345678 or +254712345678.",
    )


@router.put("/shops/{shop_id}/store-profile")
def update_store_profile(
    shop_id: str,
    payload: dict = Body(...),
    user=Depends(require_roles("owner", "admin")),
):
    db = get_db()

    shop = db.shops.find_one({"_id": shop_id})
    if not shop:
        raise HTTPException(status_code=404, detail="Shop not found")

    if not _is_owner_scope(user, shop):
        raise HTTPException(status_code=403, detail="Not allowed")

    allowed_fields = {
        "name",
        "description",
        "category",
        "logo",
        "banner",
        "phone",
        "whatsapp_phone",
        "address",
        "latitude",
        "longitude",
        "facebook_url",
        "instagram_url",
        "x_url",
    }

    updates = {}

    for field in allowed_fields.intersection(payload):
        value = payload[field]

        if field in {"latitude", "longitude"}:
            if value in (None, ""):
                updates[field] = None
            else:
                try:
                    number = float(value)
                except (TypeError, ValueError):
                    raise HTTPException(status_code=400, detail=f"Invalid {field}")

                limit = 90 if field == "latitude" else 180
                if not -limit <= number <= limit:
                    raise HTTPException(status_code=400, detail=f"Invalid {field}")

                updates[field] = number
            continue

        if value is None:
            updates[field] = ""
            continue

        value = str(value).strip()

        limits = {
            "name": 120,
            "description": 1000,
            "category": 80,
            "logo": 500,
            "banner": 500,
            "phone": 30,
            "whatsapp_phone": 30,
            "address": 300,
            "facebook_url": 500,
            "instagram_url": 500,
            "x_url": 500,
        }

        if len(value) > limits[field]:
            raise HTTPException(status_code=400, detail=f"{field} is too long")

        if field == "name" and not value:
            raise HTTPException(status_code=400, detail="Shop name cannot be empty")

        if field == "whatsapp_phone":
            value = _normalize_whatsapp_phone(value)

        if field in {"facebook_url", "instagram_url", "x_url"}:
            if value:
                try:
                    parsed_url = urlsplit(value)
                    hostname = parsed_url.hostname
                    parsed_url.port  # Validate the port if one is supplied.
                    valid_url = (
                        parsed_url.scheme in {"http", "https"}
                        and bool(hostname)
                        and not any(char.isspace() for char in parsed_url.netloc)
                    )
                except ValueError:
                    valid_url = False

                if not valid_url:
                    raise HTTPException(
                        status_code=400,
                        detail=f"{field} must be a valid HTTP or HTTPS URL",
                    )

        updates[field] = value

    if not updates:
        raise HTTPException(
            status_code=400,
            detail="No valid profile fields supplied",
        )

    updates["updated_at"] = datetime.now(timezone.utc).isoformat()

    db.shops.update_one({"_id": shop_id}, {"$set": updates})
    updated = db.shops.find_one({"_id": shop_id})

    return {
        "message": "Store profile updated successfully",
        "shop": {
            "_id": str(updated["_id"]),
            **{field: updated.get(field) for field in allowed_fields},
        },
    }


MAX_STOREFRONT_IMAGE_BYTES = 5 * 1024 * 1024
ALLOWED_STOREFRONT_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}


def _upload_storefront_image_bytes(contents: bytes, shop_id: str, kind: str) -> str:
    """Upload a shop logo or banner to its dedicated Cloudinary folder."""
    import cloudinary
    from cloudinary import uploader
    from cloudinary.utils import cloudinary_url

    if not os.getenv("CLOUDINARY_URL"):
        raise HTTPException(status_code=503, detail="Image storage is not configured")

    config = cloudinary.config(secure=True)
    if not config.cloud_name:
        raise HTTPException(status_code=503, detail="Image storage is not configured")

    try:
        result = uploader.upload(
            contents,
            folder=f"dukayko/storefronts/{shop_id}",
            resource_type="image",
            allowed_formats=["jpg", "jpeg", "png", "webp"],
        )
        delivery_url, _ = cloudinary_url(
            result["public_id"],
            secure=True,
            transformation=[
                {"width": 1800 if kind == "banner" else 1000,
                 "height": 1000 if kind == "banner" else 1000,
                 "crop": "limit"},
                {"quality": "auto", "fetch_format": "auto"},
            ],
        )
        return delivery_url
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail="Storefront image upload failed. Please try again.",
        ) from exc


@router.post("/shops/{shop_id}/storefront-image")
async def upload_storefront_image(
    shop_id: str,
    kind: str = Form(...),
    image: UploadFile = File(...),
    user=Depends(require_roles("owner", "admin")),
):
    db = get_db()
    shop = db.shops.find_one({"_id": shop_id})

    if not shop:
        raise HTTPException(status_code=404, detail="Shop not found")
    if not _is_owner_scope(user, shop):
        raise HTTPException(status_code=403, detail="Not allowed")
    if kind not in {"logo", "banner"}:
        raise HTTPException(status_code=400, detail="Image kind must be logo or banner")
    if image.content_type not in ALLOWED_STOREFRONT_IMAGE_TYPES:
        raise HTTPException(status_code=400, detail="Use a JPG, PNG, or WebP image")

    contents = await image.read(MAX_STOREFRONT_IMAGE_BYTES + 1)
    if not contents:
        raise HTTPException(status_code=400, detail="The selected image is empty")
    if len(contents) > MAX_STOREFRONT_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="Images must be 5 MB or smaller")

    image_url = await run_in_threadpool(
        _upload_storefront_image_bytes, contents, shop_id, kind
    )
    db.shops.update_one(
        {"_id": shop_id},
        {"$set": {
            kind: image_url,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }},
    )

    return {"message": f"Store {kind} uploaded successfully", kind: image_url}


SUBSCRIPTION_PRICES_KES = {
    "pos": 500,
    "pos_online": 1000,
}


@router.post("/shops/{shop_id}/subscribe")
def subscribe_shop(
    shop_id: str,
    payload: dict = Body(...),
    user=Depends(require_roles("owner", "admin")),
):
    """Start a Paystack checkout for a subscription plan.

    Activation NEVER happens here — it's driven exclusively by the
    verified Paystack webhook/verify flow which flips the shop's plan
    only after `charge.success`. This endpoint returns the
    authorization_url the client should redirect to.
    """
    from backend.routers.payments import paystack_initialize

    db = get_db()
    plan = payload.get("plan")
    if plan not in {"pos", "pos_online"}:
        raise HTTPException(status_code=400, detail="Invalid plan")

    shop = db.shops.find_one({"_id": shop_id})
    if not shop:
        raise HTTPException(status_code=404, detail="Shop not found")
    if user["role"] != "admin" and shop.get("owner_id") != user["_id"]:
        raise HTTPException(status_code=403, detail="Not allowed")

    # Admin override — admins can set plans without payment (internal tool).
    if user["role"] == "admin" and payload.get("admin_override") is True:
        online = plan == "pos_online"
        activation_start = datetime.now(timezone.utc)
        subscription_end = activation_start + timedelta(days=30)
        start_iso = activation_start.isoformat()
        end_iso = subscription_end.isoformat()

        db.shops.update_one(
            {"_id": shop_id},
            {"$set": {
                "subscription_plan": plan,
                "subscription_status": "active",
                "subscription_start": start_iso,
                "subscription_end": end_iso,
                "online_enabled": online,
                "is_online_enabled": online,
                "pos_enabled": True,
            }},
        )
        db.subscriptions.update_one(
            {"shop_id": shop_id},
            {"$set": {
                "plan": plan,
                "status": "active",
                "is_paid": True,
                "subscription_start": start_iso,
                "subscription_end": end_iso,
            }},
            upsert=True,
        )
        return {
            "activated": True,
            "plan": plan,
            "online_enabled": online,
            "subscription_end": end_iso,
            "admin_override": True,
        }

    # An active introductory trial cannot be converted or prepaid through
    # checkout. Owners can purchase once the trial expires. Admin overrides
    # remain available for controlled support operations above.
    current_subscription = get_subscription(db, shop_id)
    if current_subscription.get("trial_active"):
        raise HTTPException(
            status_code=409,
            detail=(
                "This shop is still on its free trial. "
                "You can subscribe after the trial expires."
            ),
        )

    email = user.get("email") or shop.get("contact_email")
    if not email:
        raise HTTPException(status_code=400, detail="Owner email is required for payment")

    amount = SUBSCRIPTION_PRICES_KES.get(plan)
    base_url = os.getenv("APP_BASE_URL", "").rstrip("/")
    callback_url = payload.get("callback_url") or (
        f"{base_url}/owner?sub=verify" if base_url else None
    )

    init = paystack_initialize(
        payload={
            "email": email,
            "amount": amount,
            "currency": payload.get("currency", "KES"),
            "shop_id": shop_id,
            "subscription_plan": plan,
            "payment_type": "subscription",
            "callback_url": callback_url,
        },
        user=user,
    )

    return {
        "activated": False,
        "plan": plan,
        "amount": amount,
        "currency": "KES",
        "authorization_url": init.get("authorization_url"),
        "reference": init.get("reference"),
        "public_key": init.get("public_key"),
        "message": "Complete payment to activate this plan.",
    }


# =========================================================
# 🛟 OWNER — RECOVER STUCK ONLINE ACTIVATION
# Used when a shop owner says "I paid but my shop link still
# says 'not currently selling online'". Verifies the latest
# successful Paystack subscription payment for the shop and
# re-runs activation. Optionally accepts an explicit Paystack
# reference for surgical recovery.
# =========================================================
@router.post("/shops/{shop_id}/recover-activation")
def recover_activation(
    shop_id: str,
    payload: dict = Body(default={}),
    user=Depends(require_roles("owner", "admin", "partner")),
):
    from backend.routers.payments import _activate_subscription, paystack_verify

    db = get_db()
    shop = db.shops.find_one({"_id": shop_id})
    if not shop:
        raise HTTPException(status_code=404, detail="Shop not found")
    if not _is_owner_scope(user, shop):
        raise HTTPException(status_code=403, detail="Not allowed")

    reference = (payload.get("paystack_reference") or "").strip() or None

    # 1. Pick the candidate payment record.
    candidate = None
    if reference:
        candidate = db.payments.find_one({"reference": reference, "shop_id": shop_id})
        if not candidate:
            # Maybe the reference matches but shop_id wasn't persisted on the
            # payment row — accept it anyway if status is success.
            candidate = db.payments.find_one({"reference": reference})
    else:
        candidate = db.payments.find_one(
            {
                "shop_id": shop_id,
                "provider": "paystack",
                "subscription_plan": "pos_online",
                "status": "success",
            },
            sort=[("created_at", -1)],
        )

    # 2. If no record, hit Paystack verify directly when a reference was given.
    if not candidate and reference:
        try:
            verified = paystack_verify(reference=reference, payload=None, user=user)
        except Exception:
            verified = None
        if verified and verified.get("verified"):
            # paystack_verify upserts a payment row already; refetch & patch
            # missing shop/plan metadata so _activate_subscription can run.
            candidate = db.payments.find_one({"reference": reference})
            if candidate:
                patch = {}
                if not candidate.get("shop_id"):
                    patch["shop_id"] = shop_id
                if not candidate.get("subscription_plan"):
                    patch["subscription_plan"] = "pos_online"
                if patch:
                    db.payments.update_one(
                        {"reference": reference},
                        {"$set": patch},
                    )
                    candidate.update(patch)

    if not candidate:
        raise HTTPException(
            status_code=404,
            detail=(
                "No matching Paystack payment found for this shop. "
                "Double-check the reference, or contact support."
            ),
        )

    # 🔒 Security: refuse to repurpose another shop's payment.
    cand_shop = candidate.get("shop_id")
    if cand_shop and cand_shop != shop_id:
        raise HTTPException(
            status_code=403,
            detail="That Paystack reference belongs to a different shop.",
        )

    # 3. Force activation idempotently.
    activated = _activate_subscription(candidate)
    refreshed = db.shops.find_one({"_id": shop_id}) or {}
    return {
        "activated": bool(activated),
        "subscription_plan": refreshed.get("subscription_plan"),
        "online_enabled": bool(refreshed.get("online_enabled")),
        "reference": candidate.get("reference"),
        "amount": candidate.get("amount"),
    }


@router.delete("/shops/{shop_id}")
def delete_shop(shop_id: str, user=Depends(require_roles("owner", "admin", "partner"))):
    db = get_db()
    shop = db.shops.find_one({"_id": shop_id})
    if not shop:
        return {"message": "Shop already deleted"}
    if not _is_owner_scope(user, shop):
        raise HTTPException(status_code=403, detail="Not allowed")

    db.assignments.delete_many({"shop_id": shop_id})
    db.users.update_many(
        {"assigned_shop_ids": shop_id},
        {"$pull": {"assigned_shop_ids": shop_id}},
    )
    db.shops.delete_one({"_id": shop_id})
    db.subscriptions.delete_one({"shop_id": shop_id})
    return {"message": "Shop deleted successfully"}


@router.get("/shopkeepers")
def list_shopkeepers(user=Depends(require_roles("owner", "admin", "partner"))):
    db = get_db()
    if user["role"] == "admin":
        users = list(db.users.find({"role": "shopkeeper"}, {"password": 0, "password_hash": 0}))
        return [_normalize_id(u) for u in users]

    owner_shop_ids = [s["_id"] for s in db.shops.find({"owner_id": user["_id"]}, {"_id": 1})]
    assigned_ids = db.assignments.distinct("shopkeeper_id", {"shop_id": {"$in": owner_shop_ids}})
    created_ids = [u["_id"] for u in db.users.find({"role": "shopkeeper", "created_by_owner_id": user["_id"]}, {"_id": 1})]
    ids = list({*assigned_ids, *created_ids})
    users = list(db.users.find({"_id": {"$in": ids}, "role": "shopkeeper"}, {"password": 0, "password_hash": 0}))
    return [_normalize_id(u) for u in users]


@router.post("/shopkeepers")
def create_shopkeeper(payload: dict = Body(...), user=Depends(require_roles("owner", "admin", "partner"))):
    """Owner-scoped shopkeeper creation. Tags the new shopkeeper with created_by_owner_id
    so the owner can see them in the Shopkeepers list and assign them to shops."""
    from backend.core.security import hash_password
    db = get_db()

    phone_raw = (payload.get("phone") or "").strip()
    phone_digits = "".join(ch for ch in phone_raw if ch.isdigit())
    password = payload.get("password") or ""
    full_name = (payload.get("full_name") or "").strip()

    # Accept Kenyan local format (07... / 01...) or international format.
    if phone_digits.startswith("0") and len(phone_digits) == 10:
        phone = "+254" + phone_digits[1:]
    elif phone_digits.startswith("254") and len(phone_digits) == 12:
        phone = "+" + phone_digits
    elif phone_raw.startswith("+") and 10 <= len(phone_digits) <= 15:
        phone = "+" + phone_digits
    else:
        raise HTTPException(status_code=400, detail="Enter a valid phone number, e.g. 0712345678 or +254712345678")

    if not full_name or not password:
        raise HTTPException(status_code=400, detail="full_name, phone and password are required")
    if len(password) < 8:
        raise HTTPException(status_code=400, detail="password must be at least 8 characters")
    if db.users.find_one({"phone": phone}):
        raise HTTPException(status_code=400, detail="Phone number already registered")

    shopkeeper_id = str(uuid.uuid4())
    doc = {
        "_id": shopkeeper_id,
        "phone": phone,
        "password_hash": hash_password(password),
        "full_name": full_name,
        "role": "shopkeeper",
        "assigned_shop_ids": [],
        "created_by_owner_id": user["_id"] if user["role"] in {"owner", "partner"} else None,
        "created_at": datetime.utcnow().isoformat(),
    }
    db.users.insert_one(doc)
    return {
        "message": "Shopkeeper created",
        "shopkeeper": {
            "_id": shopkeeper_id,
            "phone": phone,
            "full_name": full_name,
            "role": "shopkeeper",
        },
    }


@router.post("/shopkeepers/{shopkeeper_id}/reset-password")
def reset_shopkeeper_password(
    shopkeeper_id: str,
    user=Depends(require_roles("owner", "admin", "partner")),
):
    """Generate a one-time temporary password for a shopkeeper in the owner's scope."""
    from backend.core.security import hash_password

    db = get_db()
    staff = db.users.find_one({"_id": shopkeeper_id, "role": "shopkeeper"})
    if not staff:
        raise HTTPException(status_code=404, detail="Shopkeeper not found")

    if user["role"] != "admin":
        # Owners can reset shopkeepers they created or that are assigned to
        # one of their own shops. Partners follow the same ownership boundary.
        owned_shop_ids = [
            shop["_id"]
            for shop in db.shops.find({"owner_id": user["_id"]}, {"_id": 1})
        ]
        created_by_owner = staff.get("created_by_owner_id") == user["_id"]
        assigned_to_owned_shop = bool(owned_shop_ids) and bool(
            db.assignments.find_one({
                "shopkeeper_id": shopkeeper_id,
                "shop_id": {"$in": owned_shop_ids},
            })
        )
        if not (created_by_owner or assigned_to_owned_shop):
            raise HTTPException(status_code=403, detail="Not allowed to reset this shopkeeper")

    # Return the temporary password once; only its hash is persisted.
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"
    temporary_password = "".join(secrets.choice(alphabet) for _ in range(14))
    now = datetime.utcnow().isoformat()
    db.users.update_one(
        {"_id": shopkeeper_id, "role": "shopkeeper"},
        {"$set": {
            "password_hash": hash_password(temporary_password),
            "must_change_password": True,
            "password_updated_at": now,
        }},
    )
    db.refresh_tokens.update_many(
        {"user_id": shopkeeper_id, "revoked": False},
        {"$set": {"revoked": True, "revoked_at": now}},
    )
    return {
        "message": "Temporary password generated. Share it privately with the shopkeeper.",
        "temporary_password": temporary_password,
        "shopkeeper": {
            "_id": shopkeeper_id,
            "full_name": staff.get("full_name") or staff.get("name") or "",
            "phone": staff.get("phone") or "",
        },
    }


@router.post("/shops/{shop_id}/shopkeepers/{shopkeeper_id}")
def assign_shopkeeper(shop_id: str, shopkeeper_id: str, user=Depends(require_roles("owner", "admin", "partner"))):
    db = get_db()
    shop = db.shops.find_one({"_id": shop_id})
    if not shop:
        raise HTTPException(status_code=404, detail="Shop not found")
    if not _is_owner_scope(user, shop):
        raise HTTPException(status_code=403, detail="Not allowed")

    staff = db.users.find_one({"_id": shopkeeper_id, "role": "shopkeeper"})
    if not staff:
        raise HTTPException(status_code=404, detail="Shopkeeper not found")

    existing = db.assignments.find_one({"shop_id": shop_id, "shopkeeper_id": shopkeeper_id})
    if not existing:
        db.assignments.insert_one({"shop_id": shop_id, "shopkeeper_id": shopkeeper_id, "owner_id": shop["owner_id"], "created_at": datetime.utcnow().isoformat()})
    db.users.update_one(
        {"_id": shopkeeper_id},
        {"$addToSet": {"assigned_shop_ids": shop_id}},
    )
    return {"message": "Shopkeeper assigned"}


@router.get("/shops/{shop_id}/assignments")
def list_assignments(shop_id: str, user=Depends(require_roles("owner", "admin", "partner"))):
    db = get_db()
    shop = db.shops.find_one({"_id": shop_id})
    if not shop:
        raise HTTPException(status_code=404, detail="Shop not found")
    if not _is_owner_scope(user, shop):
        raise HTTPException(status_code=403, detail="Not allowed")

    raw = list(db.assignments.find({"shop_id": shop_id}, {"_id": 0, "shopkeeper_id": 1, "shop_id": 1}))
    sk_ids = [a["shopkeeper_id"] for a in raw]
    users = {u["_id"]: u for u in db.users.find(
        {"_id": {"$in": sk_ids}, "role": "shopkeeper"},
        {"password": 0, "password_hash": 0},
    )}
    assignments = []
    for a in raw:
        u = users.get(a["shopkeeper_id"], {})
        assignments.append({
            "shop_id": a["shop_id"],
            "shopkeeper_id": a["shopkeeper_id"],
            "shopkeeper_name": u.get("full_name") or u.get("name") or "",
            "shopkeeper_email": u.get("email") or "",
            "shopkeeper_phone": u.get("phone") or "",
        })
    return {"assignments": assignments}


@router.post("/shops/{shop_id}/shopkeepers/{shopkeeper_id}/unassign")
def unassign_shopkeeper(shop_id: str, shopkeeper_id: str, user=Depends(require_roles("owner", "admin", "partner"))):
    db = get_db()
    shop = db.shops.find_one({"_id": shop_id})
    if not shop:
        raise HTTPException(status_code=404, detail="Shop not found")
    if not _is_owner_scope(user, shop):
        raise HTTPException(status_code=403, detail="Not allowed")

    db.assignments.delete_one({"shop_id": shop_id, "shopkeeper_id": shopkeeper_id})
    db.users.update_one(
        {"_id": shopkeeper_id},
        {"$pull": {"assigned_shop_ids": shop_id}},
    )
    return {"message": "Shopkeeper unassigned successfully"}


@router.get("/sales")
def get_sales(user=Depends(require_roles("owner", "admin", "partner"))):
    db = get_db()
    if user["role"] in {"owner", "partner"}:
        shops = list(db.shops.find({"owner_id": user["_id"]}, {"_id": 1, "name": 1, "subscription_plan": 1}))
    else:
        shops = list(db.shops.find({}, {"_id": 1, "name": 1, "subscription_plan": 1}))

    shop_by_id = {}
    for s in shops:
        sub = get_subscription(db, s["_id"])
        shop_by_id[s["_id"]] = {
            "name": s.get("name") or s["_id"],
            "plan": sub["plan"],
            "can_use_online": sub["features"]["online"],
        }

    shop_ids = list(shop_by_id.keys())

    orders = list(
        db.orders.find(
            {"shop_id": {"$in": shop_ids}, "payment_status": "confirmed"},
            {
                "_id": 1, "shop_id": 1, "total": 1, "created_at": 1,
                "created_by": 1, "customer_id": 1, "order_source": 1,
                "payment_method": 1, "profit": 1,
            },
        )
        .sort("created_at", -1)
        .limit(1000)
    )

    def is_online_order(o: dict) -> bool:
        # Online orders come from customer checkout; they have customer_id and no created_by operator
        if o.get("order_source") == "online":
            return True
        return bool(o.get("customer_id")) and not o.get("created_by")

    total_pos = 0.0
    total_online = 0.0
    total_orders = 0
    total_profit = 0.0

    per_shop = {
        sid: {
            "shop_id": sid,
            "shop_name": meta["name"],
            "plan": meta["plan"],
            "pos_revenue": 0.0,
            "online_revenue": 0.0,
            "orders": 0,
            "revenue": 0.0,
        }
        for sid, meta in shop_by_id.items()
    }

    recent = []
    for o in orders:
        sid = o["shop_id"]
        amount = float(o.get("total", 0))
        meta = shop_by_id.get(sid, {"name": sid, "plan": "expired", "can_use_online": False})
        online_flag = is_online_order(o)

        # Rule: online sales only counted for shops on a plan that includes online
        counts_online = online_flag and bool(meta.get("can_use_online"))

        if counts_online:
            total_online += amount
            per_shop[sid]["online_revenue"] += amount
        else:
            total_pos += amount
            per_shop[sid]["pos_revenue"] += amount

        per_shop[sid]["orders"] += 1
        per_shop[sid]["revenue"] += amount
        total_orders += 1
        total_profit += float(o.get("profit", 0) or 0)

        if len(recent) < 20:
            recent.append({
                "_id": str(o["_id"]),
                "shop_id": sid,
                "shop_name": meta["name"],
                "total": amount,
                "created_at": o.get("created_at"),
                "source": "online" if counts_online else "pos",
                "payment_method": o.get("payment_method"),
            })

    total_revenue = total_pos + total_online
    avg_order = (total_revenue / total_orders) if total_orders else 0

    return {
        "revenue": round(total_revenue, 2),
        "pos_revenue": round(total_pos, 2),
        "online_revenue": round(total_online, 2),
        "profit": round(total_profit, 2),
        "orders": total_orders,
        "avg_order": round(avg_order, 2),
        "shops": list(per_shop.values()),
        "recent": recent,
    }
