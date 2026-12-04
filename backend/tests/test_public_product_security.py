from backend.routers.public import _public_product_view


def test_public_product_excludes_internal_financial_and_owner_fields():
    product = {
        "_id": "product-1",
        "name": "Sugar",
        "description": "White sugar",
        "category": "Groceries",
        "price": 180,
        "buying_price": 150,
        "wholesale_price": 160,
        "shop_id": "shop-1",
        "created_by": "owner-1",
        "inventory_operation_ids": ["operation-1"],
        "reserved": 5,
        "stock": 20,
        "image": "/static/sugar.jpg",
    }

    result = _public_product_view(product)

    assert result["_id"] == "product-1"
    assert result["name"] == "Sugar"
    assert result["price"] == 180
    assert result["stock"] == 20
    assert result["image"] == "/static/sugar.jpg"

    for field in (
        "buying_price",
        "wholesale_price",
        "shop_id",
        "created_by",
        "inventory_operation_ids",
        "reserved",
    ):
        assert field not in result


def test_public_product_sanitizes_nested_variants():
    product = {
        "_id": "product-2",
        "name": "Shoes",
        "price": 1000,
        "product_type": "variant",
        "variants": [
            {
                "name": "Small",
                "price": 900,
                "stock": 4,
                "buying_price": 600,
                "reserved": 2,
                "internal_id": "secret",
            }
        ],
    }

    result = _public_product_view(product)

    assert result["variants"] == [
        {"name": "Small", "price": 900, "stock": 4}
    ]


def test_public_product_sanitizes_selling_units():
    product = {
        "_id": "product-3",
        "name": "Cooking Oil",
        "product_type": "unit_based",
        "base_unit": "litre",
        "base_stock_quantity": 20,
        "selling_units": [
            {
                "label": "500ml",
                "quantity": 0.5,
                "unit": "litre",
                "price": 120,
                "buying_price": 90,
                "internal_id": "secret",
            }
        ],
    }

    result = _public_product_view(product)

    assert result["selling_units"] == [
        {
            "label": "500ml",
            "quantity": 0.5,
            "unit": "litre",
            "price": 120,
        }
    ]


def test_public_product_preserves_image_aliases():
    product = {
        "_id": "product-4",
        "name": "Bread",
        "image_url": "/images/bread.jpg",
        "images": ["/images/bread-1.jpg"],
    }

    result = _public_product_view(product)

    assert result["image_url"] == "/images/bread.jpg"
    assert result["images"] == ["/images/bread-1.jpg"]


def test_public_product_ignores_malformed_nested_entries():
    product = {
        "_id": "product-5",
        "name": "Test",
        "selling_units": [None, "invalid", {"label": "Small", "price": 10}],
        "variants": [None, "invalid", {"name": "Large", "price": 20, "stock": 3}],
    }

    result = _public_product_view(product)

    assert result["selling_units"] == [{"label": "Small", "price": 10}]
    assert result["variants"] == [{"name": "Large", "price": 20, "stock": 3}]
