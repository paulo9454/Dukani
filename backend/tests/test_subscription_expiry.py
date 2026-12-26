from datetime import date, datetime, timedelta, timezone

import mongomock
import pytest

task_module = __import__(
    "backend.tasks.subscription_expiry",
    fromlist=["run_subscription_expiry_reminders"],
)


@pytest.fixture
def reminder_db(monkeypatch):
    client = mongomock.MongoClient()
    db = client["dukani_reminder_test"]
    monkeypatch.setattr(task_module, "get_db", lambda: db)
    yield db
    client.close()


@pytest.mark.parametrize("days", [7, 3, 1, 0])
def test_creates_reminder_at_each_expiry_stage(reminder_db, days):
    today = date(2026, 11, 27)
    expiry = datetime.combine(
        today + timedelta(days=days),
        datetime.min.time(),
        tzinfo=timezone.utc,
    )

    reminder_db.shops.insert_one({
        "_id": f"shop-{days}",
        "owner_id": "owner-001",
        "name": "Test Shop",
        "subscription_plan": "pos",
        "subscription_status": "active",
        "subscription_end": expiry.isoformat(),
    })

    result = task_module.run_subscription_expiry_reminders(today=today)

    notification = reminder_db.notifications.find_one({
        "shop_id": f"shop-{days}"
    })

    assert result == {"created": 1, "skipped": 0, "emails_sent": 0, "emails_failed": 0}
    assert notification is not None
    assert notification["owner_id"] == "owner-001"
    assert notification["reminder_days"] == days
    assert notification["read"] is False

    expected_type = (
        "SUBSCRIPTION_EXPIRED" if days == 0 else "SUBSCRIPTION_EXPIRY"
    )
    assert notification["type"] == expected_type


def test_running_task_twice_does_not_duplicate_reminder(reminder_db):
    today = date(2026, 11, 27)
    expiry = datetime(2026, 12, 4, tzinfo=timezone.utc)

    reminder_db.shops.insert_one({
        "_id": "shop-duplicate",
        "owner_id": "owner-001",
        "name": "Duplicate Test",
        "subscription_plan": "pos",
        "subscription_status": "active",
        "subscription_end": expiry.isoformat(),
    })

    first = task_module.run_subscription_expiry_reminders(today=today)
    second = task_module.run_subscription_expiry_reminders(today=today)

    assert first == {"created": 1, "skipped": 0, "emails_sent": 0, "emails_failed": 0}
    assert second == {"created": 0, "skipped": 1, "emails_sent": 0, "emails_failed": 0}
    assert reminder_db.notifications.count_documents({
        "shop_id": "shop-duplicate"
    }) == 1


def test_trial_uses_trial_end_date(reminder_db):
    today = date(2026, 11, 27)
    expiry = datetime(2026, 11, 28, tzinfo=timezone.utc)

    reminder_db.shops.insert_one({
        "_id": "shop-trial",
        "owner_id": "owner-002",
        "name": "Trial Shop",
        "subscription_plan": "trial",
        "subscription_status": "trial",
        "trial_end_at": expiry.isoformat(),
    })

    result = task_module.run_subscription_expiry_reminders(today=today)

    notification = reminder_db.notifications.find_one({
        "shop_id": "shop-trial"
    })

    assert result == {"created": 1, "skipped": 0, "emails_sent": 0, "emails_failed": 0}
    assert notification["reminder_days"] == 1
    assert "free trial" in notification["message"]


def test_missing_or_invalid_expiry_is_skipped(reminder_db):
    reminder_db.shops.insert_many([
        {
            "_id": "shop-missing",
            "owner_id": "owner-003",
            "subscription_plan": "pos",
            "subscription_status": "active",
        },
        {
            "_id": "shop-invalid",
            "owner_id": "owner-003",
            "subscription_plan": "pos",
            "subscription_status": "active",
            "subscription_end": "not-a-date",
        },
    ])

    result = task_module.run_subscription_expiry_reminders(
        today=date(2026, 11, 27)
    )

    assert result == {"created": 0, "skipped": 0, "emails_sent": 0, "emails_failed": 0}
    assert reminder_db.notifications.count_documents({}) == 0



def test_sends_one_email_and_marks_notification(reminder_db, monkeypatch):
    today = date(2026, 11, 27)
    expiry = datetime(2026, 12, 4, tzinfo=timezone.utc)
    reminder_db.users.insert_one({"_id": "owner-email", "email": "owner@example.com"})
    reminder_db.shops.insert_one({
        "_id": "shop-email",
        "owner_id": "owner-email",
        "name": "Email Shop",
        "subscription_plan": "pos",
        "subscription_status": "active",
        "subscription_end": expiry.isoformat(),
    })
    sent = []
    monkeypatch.setattr(
        task_module,
        "send_subscription_expiry_email",
        lambda **kwargs: sent.append(kwargs) or {"sent": True, "reason": "ok"},
    )

    first = task_module.run_subscription_expiry_reminders(today=today)
    second = task_module.run_subscription_expiry_reminders(today=today)

    notification = reminder_db.notifications.find_one({"shop_id": "shop-email"})
    assert first["emails_sent"] == 1
    assert second["emails_sent"] == 0
    assert len(sent) == 1
    assert sent[0]["email"] == "owner@example.com"
    assert notification["email_sent"] is True


def test_daily_runner_claims_only_once(reminder_db, monkeypatch):
    today = date(2026, 11, 27)
    monkeypatch.setattr(task_module, "datetime", type(
        "FixedDateTime",
        (datetime,),
        {"now": classmethod(lambda cls, tz=None: datetime(2026, 11, 27, 9, tzinfo=timezone.utc))},
    ))
    monkeypatch.setattr(task_module, "run_subscription_expiry_reminders", lambda today=None: {
        "created": 0, "skipped": 0, "emails_sent": 0, "emails_failed": 0
    })

    first = task_module.run_subscription_expiry_reminders_once_per_day()
    second = task_module.run_subscription_expiry_reminders_once_per_day()

    assert first["ran"] is True
    assert second == {"ran": False, "reason": "already_claimed"}
