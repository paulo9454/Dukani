import mongomock
import pytest

from backend.services import inventory


@pytest.fixture
def inventory_db(monkeypatch):
    client = mongomock.MongoClient()
    db = client["dukani_inventory_test"]
    monkeypatch.setattr(inventory, "get_db", lambda: db)
    yield db
    client.close()


def add_order(db, payment_status="pending", items=None):
    db.orders.insert_one({
        "_id": "order-001",
        "shop_id": "shop-001",
        "payment_status": payment_status,
        "status": "pending",
        "stock_reserved": True,
        "stock_restored": False,
        "reservation_committed": False,
        "items": items or [],
    })


def test_unreserved_order_cannot_restore_or_commit_stock(inventory_db):
    db = inventory_db
    db.products.insert_one({
        "_id": "product-001",
        "shop_id": "shop-001",
        "stock": 8,
        "reserved": 0,
    })

    db.orders.insert_one({
        "_id": "unreserved-order",
        "shop_id": "shop-001",
        "payment_status": "pending",
        "stock_reserved": False,
        "items": [{"product_id": "product-001", "quantity": 2}],
    })

    assert inventory.restore_order_stock("unreserved-order") is False

    db.orders.update_one(
        {"_id": "unreserved-order"},
        {"$set": {"payment_status": "success"}},
    )
    assert inventory.commit_order_reservation("unreserved-order") is False

    product = db.products.find_one({"_id": "product-001"})
    assert product["stock"] == 8
    assert product["reserved"] == 0


def test_restore_standard_stock_only_once(inventory_db):
    db = inventory_db
    db.products.insert_one({
        "_id": "product-001",
        "shop_id": "shop-001",
        "stock": 8,
        "reserved": 2,
    })
    add_order(db, items=[
        {"product_id": "product-001", "quantity": 2}
    ])

    assert inventory.restore_order_stock("order-001") is True
    assert inventory.restore_order_stock("order-001") is True

    product = db.products.find_one({"_id": "product-001"})
    order = db.orders.find_one({"_id": "order-001"})

    assert product["stock"] == 10
    assert product["reserved"] == 0
    assert order["stock_restored"] is True


def test_commit_standard_reservation_only_once(inventory_db):
    db = inventory_db
    db.products.insert_one({
        "_id": "product-001",
        "shop_id": "shop-001",
        "stock": 8,
        "reserved": 2,
    })
    add_order(db, payment_status="success", items=[
        {"product_id": "product-001", "quantity": 2}
    ])
    db.orders.update_one(
        {"_id": "order-001"},
        {"$set": {"inventory_resolution": "committed"}},
    )

    assert inventory.commit_order_reservation("order-001") is True
    assert inventory.commit_order_reservation("order-001") is True

    product = db.products.find_one({"_id": "product-001"})
    order = db.orders.find_one({"_id": "order-001"})

    assert product["stock"] == 8
    assert product["reserved"] == 0
    assert order["reservation_committed"] is True


def test_partial_commit_can_resume_without_double_adjustment(
    inventory_db, monkeypatch
):
    db = inventory_db

    for product_id in ("product-001", "product-002"):
        db.products.insert_one({
            "_id": product_id,
            "shop_id": "shop-001",
            "stock": 8,
            "reserved": 2,
        })

    add_order(
        db,
        payment_status="success",
        items=[
            {"product_id": "product-001", "quantity": 2},
            {"product_id": "product-002", "quantity": 2},
        ],
    )

    original_update_one = db.products.update_one
    failed = {"done": False}

    def fail_once(query, update, *args, **kwargs):
        if query.get("_id") == "product-002" and not failed["done"]:
            failed["done"] = True
            raise RuntimeError("Simulated interruption")
        return original_update_one(query, update, *args, **kwargs)

    monkeypatch.setattr(db.products, "update_one", fail_once)

    with pytest.raises(RuntimeError, match="Simulated interruption"):
        inventory.commit_order_reservation("order-001")

    monkeypatch.setattr(db.products, "update_one", original_update_one)

    first = db.products.find_one({"_id": "product-001"})
    second = db.products.find_one({"_id": "product-002"})

    assert first["reserved"] == 0
    assert second["reserved"] == 2

    assert inventory.commit_order_reservation("order-001") is True

    first = db.products.find_one({"_id": "product-001"})
    second = db.products.find_one({"_id": "product-002"})
    order = db.orders.find_one({"_id": "order-001"})

    assert first["stock"] == 8
    assert first["reserved"] == 0
    assert second["stock"] == 8
    assert second["reserved"] == 0
    assert order["reservation_committed"] is True


def test_restore_unit_based_stock_only_once(inventory_db):
    db = inventory_db
    db.products.insert_one({
        "_id": "product-unit",
        "shop_id": "shop-001",
        "base_stock_quantity": 9750,
        "reserved_base": 250,
    })
    add_order(db, items=[
        {
            "product_id": "product-unit",
            "quantity": 1,
            "unit_label": "250g",
            "unit_quantity": 250,
        }
    ])

    assert inventory.restore_order_stock("order-001") is True
    assert inventory.restore_order_stock("order-001") is True

    product = db.products.find_one({"_id": "product-unit"})
    assert product["base_stock_quantity"] == 10000
    assert product["reserved_base"] == 0


def test_restore_variant_stock_only_once(inventory_db):
    db = inventory_db
    db.products.insert_one({
        "_id": "product-variant",
        "shop_id": "shop-001",
        "variants": [
            {"name": "Small", "stock": 8, "reserved": 2},
            {"name": "Large", "stock": 5, "reserved": 0},
        ],
    })
    add_order(db, items=[
        {
            "product_id": "product-variant",
            "quantity": 2,
            "variant_name": "Small",
        }
    ])

    assert inventory.restore_order_stock("order-001") is True
    assert inventory.restore_order_stock("order-001") is True

    product = db.products.find_one({"_id": "product-variant"})
    small = next(v for v in product["variants"] if v["name"] == "Small")

    assert small["stock"] == 10
    assert small["reserved"] == 0


def test_successful_payment_cannot_restore_stock(inventory_db):
    db = inventory_db
    db.products.insert_one({
        "_id": "product-001",
        "shop_id": "shop-001",
        "stock": 8,
        "reserved": 2,
    })
    add_order(db, payment_status="success", items=[
        {"product_id": "product-001", "quantity": 2}
    ])
    db.orders.update_one(
        {"_id": "order-001"},
        {"$set": {"inventory_resolution": "committed"}},
    )

    assert inventory.restore_order_stock("order-001") is False

    product = db.products.find_one({"_id": "product-001"})
    assert product["stock"] == 8
    assert product["reserved"] == 2


def test_expired_order_cannot_commit_reservation(inventory_db):
    db = inventory_db
    db.products.insert_one({
        "_id": "product-001",
        "shop_id": "shop-001",
        "stock": 8,
        "reserved": 2,
    })
    add_order(db, payment_status="expired", items=[
        {"product_id": "product-001", "quantity": 2}
    ])
    db.orders.update_one(
        {"_id": "order-001"},
        {"$set": {"inventory_resolution": "restored"}},
    )

    assert inventory.commit_order_reservation("order-001") is False

    product = db.products.find_one({"_id": "product-001"})
    assert product["stock"] == 8
    assert product["reserved"] == 2


def test_partial_restore_can_resume_without_double_adjustment(
    inventory_db, monkeypatch
):
    db = inventory_db

    for product_id in ("product-001", "product-002"):
        db.products.insert_one({
            "_id": product_id,
            "shop_id": "shop-001",
            "stock": 8,
            "reserved": 2,
        })

    add_order(db, items=[
        {"product_id": "product-001", "quantity": 2},
        {"product_id": "product-002", "quantity": 2},
    ])

    original_update_one = db.products.update_one
    failed = {"done": False}

    def fail_once(query, update, *args, **kwargs):
        if query.get("_id") == "product-002" and not failed["done"]:
            failed["done"] = True
            raise RuntimeError("Simulated interruption")
        return original_update_one(query, update, *args, **kwargs)

    monkeypatch.setattr(db.products, "update_one", fail_once)

    with pytest.raises(RuntimeError, match="Simulated interruption"):
        inventory.restore_order_stock("order-001")

    monkeypatch.setattr(db.products, "update_one", original_update_one)

    assert inventory.restore_order_stock("order-001") is True

    first = db.products.find_one({"_id": "product-001"})
    second = db.products.find_one({"_id": "product-002"})

    assert first["stock"] == 10
    assert first["reserved"] == 0
    assert second["stock"] == 10
    assert second["reserved"] == 0

    assert db.orders.find_one({"_id": "order-001"})["stock_restored"] is True
