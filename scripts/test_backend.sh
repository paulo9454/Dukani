#!/usr/bin/env bash
set -euo pipefail

# Tests must run against an isolated in-memory mongomock database.
# Override inherited environment values so a developer's .env or shell
# cannot accidentally point pytest at the live Atlas database.
export TESTING=1
export DB_NAME=dukani_test
export PYTHONPATH=.

if [[ ! -d .venv ]]; then
  python -m venv .venv
fi
source .venv/bin/activate
pip install -r backend/requirements.txt

python - <<'PY'
import os
assert os.environ.get("TESTING") == "1"
assert os.environ.get("DB_NAME", "").endswith("_test")
print("Safe test configuration confirmed: isolated mongomock / dukani_test")
PY

# Ignore historical backup scripts and the credits/trial integration suite.
# That suite calls a separately deployed API and connects directly to MongoDB;
# it must only run against an explicitly provisioned disposable test service/DB.
pytest backend/tests -q \
  --ignore=backend/tests/_test_backups \
  --ignore=backend/tests/test_credits_trial.py
