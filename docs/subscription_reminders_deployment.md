# Dukani Subscription Reminder Automation

## 1. Purpose

Automatically create in-app notifications for shop owners before their free trial or paid subscription expires.

The reminder engine currently supports:
- 7 days before expiry
- 3 days before expiry
- 1 day before expiry
- On the expiry date

Notifications are stored in MongoDB and displayed through the existing owner notification page.

## 2. Current implementation

- Reminder logic: `backend/tasks/subscription_expiry.py`
- Celery application: `backend/core/celery_app.py`
- Application settings: `backend/core/settings.py`
- Existing daily report task: `backend/tasks/reports.py`
- Owner notification API: `backend/routers/notifications.py`
- Owner notification interface: `frontend/src/apps/owner/components/Notifications.jsx`

The reminder task is registered as:

`backend.tasks.subscription_expiry.run_subscription_expiry_reminders_task`

## 3. Schedule

Timezone: `Africa/Nairobi`

| Task | Schedule |
|---|---|
| Daily business report | 7:00 AM |
| Subscription expiry reminders | 7:05 AM |

Celery Beat must run continuously for scheduled reminders to be dispatched.

A Celery worker must also be running to execute dispatched tasks.

## 4. Environment configuration

Configure this environment variable for the API, worker and scheduler:

`REDIS_URL`

Its value must be the connection URL supplied by the Redis service.

Local development defaults to:

`redis://127.0.0.1:6379/0`

Do not commit production Redis credentials or passwords to Git.

All three application services must use the same MongoDB connection and database configuration.

## 5. Planned Render architecture

Keep the existing `dukani-backend` service as the FastAPI web service.

After the Render upgrade, configure:

### Service A: dukani-backend

Build command:

`pip install -r backend/requirements.txt`

Start command:

`python -m uvicorn backend.server:app --host 0.0.0.0 --port $PORT`

### Service B: dukani-worker

Use the same repository, branch, build command and environment configuration.

Start command:

`celery -A backend.core.celery_app:celery worker --loglevel=info`

### Service C: dukani-scheduler

Use the same repository, branch, build command and environment configuration.

Start command:

`celery -A backend.core.celery_app:celery beat --loglevel=info`

### Redis

Create a Redis-compatible service and configure `REDIS_URL` using its connection URL.

Do not use the local `127.0.0.1` Redis address for separate production services.

Before creating paid resources, check the current Render pricing and service requirements.

## 6. Local verification already completed

- Celery 5.4.0 and Redis client 5.3.1 installed in the local virtual environment.
- Both Celery tasks registered successfully.
- Daily schedules verified in the Africa/Nairobi timezone.
- Subscription expiry tests passed.
- Notification API tests passed.
- Owner notification integration test passed.
- Registered Celery task executed synchronously against an isolated mongomock database.
- Duplicate reminder prevention verified.

## 7. Pending work

- [ ] Run a real local Redis instance and verify broker connectivity.
- [ ] Test a separate Celery worker and Beat process.
- [ ] Verify scheduled dispatch and execution using logs.
- [ ] Review production notification delivery requirements.
- [ ] Decide whether email and SMS reminders are required.
- [ ] Review Render pricing before creating worker, scheduler and Redis services.
- [ ] Configure the production `REDIS_URL`.
- [ ] Deploy worker and scheduler without changing the existing API start command.
- [ ] Verify a real owner receives and can read a subscription reminder in production.

## 8. Important production notes

- The current reminder task creates in-app MongoDB notifications only.
- Email and SMS delivery are not implemented by this reminder task.
- Do not run multiple independent Beat schedulers for the same schedule.
- Keep the worker and scheduler on the same application code version.
- Preserve the existing daily business report schedule.
- Do not expose Redis credentials in source code, logs or committed files.
- Do not consider the automation production-ready until live scheduling and delivery have been verified.
