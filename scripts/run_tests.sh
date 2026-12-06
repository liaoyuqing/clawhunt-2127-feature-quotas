#!/usr/bin/env bash
# Run the full test suite against a real PostgreSQL 16 and a real Redis 3.0+.
#
# Usage:
#   createdb -h <host> -p 5432 -U postgres gw_quotas_test
#   export DATABASE_URL="postgresql+psycopg://postgres:CHANGE_ME@<host>:5432/gw_quotas_test"
#   export REDIS_URL="redis://<host>:6379/11"
#   bash scripts/run_tests.sh              # add -k/-x etc. to pass pytest args through
#
# The script applies the Alembic migration to the target database first, then runs
# pytest. tests/conftest.py re-creates the schema and flushes the test Redis db, so
# pointing it at a throw-away database and a dedicated Redis db (e.g. /11) is enough.
set -euo pipefail

: "${DATABASE_URL:?DATABASE_URL is required, e.g. postgresql+psycopg://postgres:CHANGE_ME@<host>:5432/gw_quotas_test}"
: "${REDIS_URL:?REDIS_URL is required, e.g. redis://<host>:6379/11}"
export GW_QUOTA_TZ="${GW_QUOTA_TZ:-Asia/Shanghai}"

cd "$(dirname "$0")/.."

echo "[run_tests] python: $(python -V 2>&1)"
echo "[run_tests] alembic upgrade head on ${DATABASE_URL%%\?*}"
python -m alembic upgrade head

echo "[run_tests] pytest"
python -m pytest -v "$@"
