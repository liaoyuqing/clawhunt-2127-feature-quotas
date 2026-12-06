"""Test harness: real PostgreSQL 16 + real Redis, app served by a live uvicorn.

Environment (all optional, defaults are for a local dev box):
    DATABASE_URL   must point at a disposable database, the suite recreates the
                   gw_* tables through Alembic and truncates them per test
    REDIS_URL      must point at a disposable Redis logical database (default db 11)
    GW_QUOTA_TZ    timezone used for day/month windows (default Asia/Shanghai)
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ.setdefault(
    "DATABASE_URL", "postgresql+psycopg://postgres:postgres@127.0.0.1:5432/gw_quotas_test"
)
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/11")
os.environ.setdefault("GW_QUOTA_TZ", "Asia/Shanghai")
os.environ.setdefault("GW_ADMIN_TOKEN", "test-admin-token-2127")
os.environ.setdefault("GW_ADMIN_OPERATOR", "gateway-admin")
os.environ.setdefault("GW_EVENT_LOG_PATH", str(ROOT / "var" / "events.test.jsonl"))


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="session", autouse=True)
def migrated_database():
    """Prove the Alembic migration by rebuilding the schema from scratch."""
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    subprocess.run(
        [sys.executable, "-m", "alembic", "downgrade", "base"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"alembic upgrade head failed:\n{result.stdout}\n{result.stderr}")
    yield
    from app.core.db import get_engine

    get_engine().dispose()


@pytest.fixture(scope="session")
def api_base_url(migrated_database):
    import uvicorn

    from app.main import create_app

    port = _free_port()
    config = uvicorn.Config(
        create_app(), host="127.0.0.1", port=port, log_level="warning", lifespan="on"
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, name="uvicorn-test", daemon=True)
    thread.start()
    deadline = time.time() + 30
    while time.time() < deadline:
        if server.started:
            break
        time.sleep(0.05)
    else:  # pragma: no cover
        raise RuntimeError("uvicorn test server did not start within 30s")
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=15)


@pytest.fixture(scope="session")
def http_client(api_base_url):
    import httpx

    with httpx.Client(
        base_url=api_base_url,
        timeout=60.0,
        limits=httpx.Limits(max_connections=120, max_keepalive_connections=60),
    ) as client:
        yield client


@pytest.fixture(autouse=True)
def clean_state(migrated_database):
    from sqlalchemy import text

    from app.core.db import get_engine
    from app.services.event_bus import event_bus
    from app.services.redis_client import get_redis

    with get_engine().begin() as conn:
        conn.execute(text("TRUNCATE TABLE gw_quota_audit_logs, gw_feature_quotas CASCADE"))
    get_redis().flushdb()
    event_bus.clear()
    yield


@pytest.fixture
def tenant():
    return {"org_id": str(uuid.uuid4()), "site_id": str(uuid.uuid4())}


@pytest.fixture
def admin_token():
    return os.environ["GW_ADMIN_TOKEN"]


@pytest.fixture
def admin_headers(tenant, admin_token):
    """The ONLY administrator credential: a bearer token from the environment.

    X-User-Id / X-Roles are deliberately absent: they must not be able to
    grant the administrator role.
    """
    return {
        "Authorization": f"Bearer {admin_token}",
        "X-Org-Id": tenant["org_id"],
        "X-Site-Id": tenant["site_id"],
    }


@pytest.fixture
def member_headers(tenant):
    return {
        "X-User-Id": "u-member-01",
        "X-Org-Id": tenant["org_id"],
        "X-Site-Id": tenant["site_id"],
    }


def create_quota(client, headers, feature_code="ai.summary", **overrides):
    payload = {
        "period": "day",
        "token_limit": 1000,
        "call_limit": 100,
        "per_user_daily_tokens": None,
        "warn_ratio": 0.8,
        "hard_reject": True,
    }
    payload.update(overrides)
    response = client.put(f"/api/gw/quotas/{feature_code}", headers=headers, json=payload)
    assert response.status_code == 200, response.text
    return response.json()