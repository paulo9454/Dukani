from fastapi import APIRouter, Query, HTTPException
from backend.db.mongo import get_db
from backend.services.geo import haversine_km
from backend.services.slug import slugify, ensure_unique_slug
from backend.services.subscription_service import get_subscription
from datetime import datetime, timezone

router = APIRouter(prefix="/api/public", tags=["Marketplace"])


# =========================
# ONLINE ACCESS
# =========================
ONLINE_ELIGIBLE_FILTER = {}

# Public-safe shop projection — exclude all secrets (consumer keys, passkey)
# even from the in-memory document so we cannot accidentally leak them.
PUBLIC_SHOP_PROJECTION = {
    "mpesa_consumer_key": 0,
    "mpesa_consumer_secret": 0,
    "mpesa_passkey": 0,
}


def _online_eligible(shop: dict) -> bool:
    db = get_db()
    try:
        sub = get_subscription(db, shop["_id"])
        return bool(sub["features"]["online"])
    except HTTPException:
        return False


def _ensure_slug(db, shop: dict) -> str:
    slug = shop.get("slug")
    if slug:
        return slug
    slug = ensure_unique_slug(db, slugify(shop.get("name") or shop["_id"]))
    db.shops.update_one({"_id": shop["_id"]}, {"$set": {"slug": slug}})
    return slug


def _public_shop_view(shop: dict, slug: str) -> dict:
    mpesa_configured = bool(
        shop.get("mpesa_consumer_key")
        and shop.get("mpesa_consumer_secret")
        and shop.get("mpesa_shortcode")
        and shop.get("mpesa_passkey")
    )
    return {
        "_id": shop["_id"],
        "slug": slug,
        "name": shop.get("name"),
        "description": shop.get("description"),
        "logo": shop.get("logo"),
        "banner": shop.get("banner") or "",
        "category": shop.get("category"),
        "address": shop.get("address"),
        "latitude": shop.get("latitude"),
        "longitude": shop.get("longitude"),
        "phone": shop.get("phone") or shop.get("contact_phone"),
        "whatsapp_phone": shop.get("whatsapp_phone") or "",
        "facebook_url": shop.get("facebook_url") or "",
        "instagram_url": shop.get("instagram_url") or "",
        "x_url": shop.get("x_url") or "",
        "subscription_plan": shop.get("subscription_plan"),
        # Payment capabilities — customer-safe (no secrets, never).
        "mpesa_configured": mpesa_configured,
        "mpesa_till_number": shop.get("mpesa_till_number") or "",
        "mpesa_paybill_number": shop.get("mpesa_paybill_number") or "",
        "mpesa_account_name": shop.get("mpesa_account_name") or shop.get("name") or "",
    }


# =========================
# PUBLIC PRODUCT SERIALIZER
# =========================
def _public_product_view(product: dict) -> dict:
    """Return only fields required by customers in the public marketplace."""
    allowed_fields = (
        "_id",
        "name",
        "description",
        "category",
        "price",
        "image",
        "image_url",
        "images",
        "product_type",
        "variant_label",
        "base_unit",
        "base_stock_quantity",
        "stock",
        "unit_type",
        "selling_units",
        "variants",
    )

    public_product = {
        field: product[field]
        for field in allowed_fields
        if field in product
    }

    if isinstance(public_product.get("selling_units"), list):
        public_product["selling_units"] = [
            {
                key: unit[key]
                for key in ("label", "quantity", "unit", "price")
                if key in unit
            }
            for unit in public_product["selling_units"]
            if isinstance(unit, dict)
        ]

    if isinstance(public_product.get("variants"), list):
        public_product["variants"] = [
            {
                key: variant[key]
                for key in ("name", "price", "stock")
                if key in variant
            }
            for variant in public_product["variants"]
            if isinstance(variant, dict)
        ]

    return public_product


# =========================
# HOME
# =========================
@router.get("/home")
def home():
    db = get_db()
    shop_ids = [
        s["_id"]
        for s in db.shops.find(
            ONLINE_ELIGIBLE_FILTER, {"_id": 1}
        ).limit(200)
    ]
    featured = list(
        db.products.find(
            {"is_public": True, "shop_id": {"$in": shop_ids}},
            {"_id": 1, "name": 1, "price": 1, "image": 1, "shop_id": 1},
        ).limit(8)
    )
    return {"hero": "Welcome to Dukayko", "featured": featured}


# =========================
# CATEGORIES
# =========================
@router.get("/categories")
def categories():
    db = get_db()
    return sorted(
        db.products.distinct(
            "category",
            {"is_public": True, "category": {"$nin": [None, ""]}},
        )
    )


# =========================
# PRODUCTS (MARKETPLACE — global filter)
# =========================
@router.get("/products")
def public_products(
    category: str | None = Query(default=None),
    shop_id: str | None = Query(default=None),
    q: str | None = Query(default=None),
):
    db = get_db()
    filters = {"is_public": True}
    if category:
        filters["category"] = category
    if shop_id:
        filters["shop_id"] = shop_id
    if q:
        filters["$or"] = [
            {"name": {"$regex": q, "$options": "i"}},
            {"description": {"$regex": q, "$options": "i"}},
        ]

    products = list(db.products.find(filters).limit(100))
    if not products:
        return []
    shop_ids = list({p.get("shop_id") for p in products if p.get("shop_id")})
    eligible_ids = {
        s["_id"]
        for s in db.shops.find(
            {"_id": {"$in": shop_ids}, **ONLINE_ELIGIBLE_FILTER},
            {"_id": 1},
        )
    }
    return [
        _public_product_view(p)
        for p in products
        if p.get("shop_id") in eligible_ids
    ]


# =========================
# PUBLIC SHOPS LIST (online only)
# =========================
@router.get("/shops")
def list_public_shops():
    db = get_db()
    out = []
    for s in db.shops.find(ONLINE_ELIGIBLE_FILTER, PUBLIC_SHOP_PROJECTION).limit(200):
        slug = _ensure_slug(db, s)
        out.append(_public_shop_view(s, slug))
    return out


# =========================
# PUBLIC SHOP BY SLUG  (Shopify-style /shop/{slug})
# =========================
@router.get("/shop/{slug}")
def public_shop_by_slug(slug: str):
    db = get_db()
    shop = db.shops.find_one({"slug": slug})
    if not shop:
        raise HTTPException(status_code=404, detail="Shop not found")
    if not _online_eligible(shop):
        raise HTTPException(status_code=403, detail="This shop is not currently selling online")
    return _public_shop_view(shop, slug)


@router.get("/shop/{slug}/products")
def public_shop_products(
    slug: str,
    q: str | None = Query(default=None),
    category: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
):
    db = get_db()
    shop = db.shops.find_one({"slug": slug})
    if not shop:
        raise HTTPException(status_code=404, detail="Shop not found")
    if not _online_eligible(shop):
        raise HTTPException(status_code=403, detail="This shop is not currently selling online")
    filters = {"shop_id": shop["_id"], "is_public": True}
    if category:
        filters["category"] = category
    if q:
        filters["$or"] = [
            {"name": {"$regex": q, "$options": "i"}},
            {"description": {"$regex": q, "$options": "i"}},
        ]
    total = db.products.count_documents(filters)
    skip = (page - 1) * limit
    items = list(db.products.find(filters).skip(skip).limit(limit))
    public_items = [_public_product_view(item) for item in items]
    return {
        "items": public_items,
        "page": page,
        "limit": limit,
        "total": total,
        "has_more": skip + len(items) < total,
    }


# =========================
# NEARBY SHOPS
# =========================
@router.get("/shops/nearby")
def nearby_shops(
    lat: float = Query(..., ge=-90, le=90),
    lng: float = Query(..., ge=-180, le=180),
):
    db = get_db()
    ranked = []
    nearby_projection = {
        "_id": 1, "slug": 1, "name": 1, "category": 1, "address": 1,
        "latitude": 1, "longitude": 1,
    }
    for shop in db.shops.find(ONLINE_ELIGIBLE_FILTER, nearby_projection).limit(200):
        try:
            shop_lat = float(shop["latitude"])
            shop_lng = float(shop["longitude"])
        except (TypeError, ValueError, KeyError):
            continue
        distance_km = haversine_km(lat, lng, shop_lat, shop_lng)
        slug = shop.get("slug") or _ensure_slug(db, shop)
        ranked.append({
            "_id": shop.get("_id"),
            "slug": slug,
            "name": shop.get("name"),
            "category": shop.get("category"),
            "address": shop.get("address"),
            "latitude": shop.get("latitude"),
            "longitude": shop.get("longitude"),
            "distance_km": round(distance_km, 3),
        })
    return sorted(ranked, key=lambda s: s["distance_km"])
