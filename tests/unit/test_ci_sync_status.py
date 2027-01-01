"""Scheduler heartbeat liveness (the retired GET /ci/sync/status must stay unregistered)."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

os.environ.setdefault("JWT_SECRET", "test-secret-key-for-heartbeat-unit-tests-32chars")

from fastapi.testclient import TestClient

from api.main import create_app
from api.v1 import ci
from api.v1.system_config import heartbeat_is_live


def test_fresh_running_heartbeat_is_live():
    now = datetime.now(UTC)
    assert heartbeat_is_live(True, now - timedelta(seconds=10), now) is True
    # Naive database timestamps are read as UTC.
    assert heartbeat_is_live(True, (now - timedelta(seconds=10)).replace(tzinfo=None), now) is True


def test_stale_stopped_or_missing_heartbeat_is_not_live():
    now = datetime.now(UTC)
    assert heartbeat_is_live(True, now - timedelta(seconds=120), now) is False
    assert heartbeat_is_live(False, now, now) is False
    assert heartbeat_is_live(True, None, now) is False


def test_retired_ci_sync_status_endpoint_is_not_registered():
    assert not hasattr(ci, "get_sync_status")
    client = TestClient(create_app(), raise_server_exceptions=False)
    assert client.get("/api/v1/ci/sync/status").status_code == 404
