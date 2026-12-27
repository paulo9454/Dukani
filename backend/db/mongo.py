from pymongo import MongoClient
from backend.core.settings import settings
import os

try:
    import mongomock
except Exception:  # pragma: no cover
    mongomock = None


_client = None


def _testing_enabled() -> bool:
    return os.getenv("TESTING", "0") == "1"


def _is_isolated_test_database() -> bool:
    return settings.db_name.endswith("_test")


def get_client():
    global _client
    if _client is not None:
        return _client

    if _testing_enabled():
        if not _is_isolated_test_database():
            raise RuntimeError(
                "TESTING=1 requires DB_NAME to end with '_test'; "
                "refusing to connect to a non-test database."
            )
        if mongomock is None:
            raise RuntimeError(
                "TESTING=1 requires mongomock; refusing to fall back to MongoDB."
            )
        _client = mongomock.MongoClient()
    else:
        _client = MongoClient(settings.mongo_url)

    return _client


def get_db():
    return get_client()[settings.db_name]


def ensure_mill_card_indexes():
    """
    Ensure physical mill-card serial numbers are globally unique.
    """
    db = get_db()

    db.mill_cards.create_index(
        [("serial_number", 1)],
        unique=True,
        name="unique_mill_card_serial_number",
    )

    db.mill_cards.create_index(
        [("account_id", 1), ("accepted_at", -1)],
        name="mill_cards_account_accepted_at",
    )

    db.mill_cards.create_index(
        [("shop_id", 1), ("status", 1)],
        name="mill_cards_shop_status",
    )

    db.customer_account_transactions.create_index(
        [("type", 1), ("metadata.order_id", 1)],
        unique=True,
        partialFilterExpression={
            "type": "pos_credit_sale",
            "metadata.order_id": {"$type": "string"},
        },
        name="unique_pos_credit_order",
    )


def reset_db():
    """
    Clear test collections only.

    This helper must never run against a real MongoDB connection or a
    database whose name is not explicitly marked as a test database.
    """
    if not _testing_enabled():
        raise RuntimeError(
            "reset_db() is disabled unless TESTING=1; refusing to clear data."
        )
    if not _is_isolated_test_database():
        raise RuntimeError(
            "reset_db() requires DB_NAME to end with '_test'; "
            "refusing to clear a non-test database."
        )
    if mongomock is None:
        raise RuntimeError(
            "reset_db() requires mongomock; refusing to clear a real database."
        )

    client = get_client()
    if not isinstance(client, mongomock.MongoClient):
        raise RuntimeError(
            "reset_db() requires an isolated mongomock client; refusing to clear data."
        )

    db = client[settings.db_name]

    for col in [
        "users",
        "shops",
        "products",
        "categories",
        "carts",
        "orders",
        "payments",
        "subscriptions",
        "trial_device_claims",
        "credit_customers",
        "customer_account_transactions",
        "mill_cards",
        "credit_ledger",
        "credit_payments_history",
        "damaged_stock",
        "suppliers",
        "refresh_tokens",
        "audit_logs",
        "idempotency_keys",
    ]:
        db[col].delete_many({})
