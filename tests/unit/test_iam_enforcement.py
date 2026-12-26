"""Contract checks against the actual FastAPI application. No live infrastructure."""
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

os.environ.setdefault("JWT_SECRET", "testing-only-iam-policy-contract-0123456789")

from api.main import create_app
from api.v1 import ci
from iam import guard
from iam.catalog import PERMISSIONS, REQUIRED, ROUTE_PERMISSIONS, builtin_permissions


def test_every_registered_api_has_an_explicit_policy():
    menus = json.loads((Path(__file__).resolve().parents[2] / "frontend/src/permissions.json").read_text("utf-8"))
    assert len(menus) == len(set(menus.values())) == 41
    assert all(code.endswith(".read") and code in builtin_permissions("super_admin") for code in menus.values())
    assert sum(code in builtin_permissions("admin") for code in menus.values()) == 36
    paths = create_app().openapi()["paths"]
    methods = {"get", "post", "patch", "put", "delete", "head", "options"}
    actual = {f"{m.upper()} {path}" for path, spec in paths.items() for m in spec if m in methods}
    assert actual == set(ROUTE_PERMISSIONS)
    assert not builtin_permissions("user")
    assert not builtin_permissions("invalid")
    for code, rule in PERMISSIONS.items():
        if rule["level"] in {"O", "D"}:
            assert all(PERMISSIONS[k]["level"] in {"O", "D"} for k in REQUIRED[code])
    assert "iam.role.assign" not in builtin_permissions("admin")
    assert "iam.user.reset" not in builtin_permissions("admin")
    assert "ci.failure.analyze" not in builtin_permissions("admin")


def test_business_routes_reject_anonymous_and_zero_permissions(monkeypatch):
    app = create_app()
    client = TestClient(app)
    assert client.get("/healthz").status_code == 200
    assert client.get("/api/v1/ci/runs").status_code == 401
    actor = SimpleNamespace(id=10, role="user", username="viewer", is_active=True)
    monkeypatch.setattr(guard, "get_current_user", AsyncMock(return_value=actor))
    access = {"permissions": [], "authorization_version": "v1"}
    monkeypatch.setattr(guard, "effective_access", AsyncMock(return_value=access))
    headers = {"Authorization": "Bearer unit-test"}
    for path in ["/api/v1/ci/runs", "/api/v1/users", "/api/v1/iam/users", "/api/v1/ci/daily-failures/export"]:
        reply = client.get(path, headers=headers)
        assert reply.status_code == 403, path
        assert "尚未登记" not in reply.text
    access["permissions"] = ["ci.failure.read"]
    assert client.post("/api/v1/ci/failure-analysis/analyze/13", headers=headers).status_code == 403
    assert client.get("/api/v1/ci/daily-failures/export", headers=headers).status_code == 403
    access["permissions"] = ["ci.workflow.watch_view"]
    watch = "/api/v1/ci/workflow-watch-config"
    assert client.get(watch, headers=headers).status_code == 403  # missing prerequisite
    access["permissions"].append("ci.workflow.read")
    monkeypatch.setattr(ci, "get_watch_config", AsyncMock(return_value=ci.WorkflowWatchConfigSchema(syncDaysBack=7)))
    assert client.get(watch, headers=headers).status_code == 200
    assert client.put(watch, json={}, headers=headers).status_code == 403
    access["permissions"] = []
    assert client.get(watch, headers=headers).status_code == 403
    actor.role = "admin"
    access["permissions"] = sorted(builtin_permissions("admin"))
    assert client.get("/api/v1/iam/roles", headers=headers).status_code == 403
    actor.role = "super_admin"
    access["permissions"] = sorted(builtin_permissions("super_admin"))
    assert client.get("/api/v1/iam/roles/unknown", headers=headers).status_code == 404
    assert client.get("/api/v1/iam/permissions", headers=headers).status_code == 200


@pytest.mark.asyncio
async def test_history_expansion_with_analysis_needs_extra_permission_and_confirmation(monkeypatch):
    from services import ci_agent_config

    request = SimpleNamespace(state=SimpleNamespace(grants=builtin_permissions("admin")))
    actor = SimpleNamespace(username="tester")
    old = ci.WorkflowWatchConfigSchema(syncDaysBack=7)
    new = ci.WorkflowWatchConfigSchema(syncDaysBack=30)
    save = AsyncMock(return_value=new)
    monkeypatch.setattr(ci, "save_watch_config", save)
    monkeypatch.setattr(ci, "get_watch_config", AsyncMock(return_value=old))
    monkeypatch.setattr(ci_agent_config, "get_ci_auto_analysis_state", AsyncMock(return_value=(True, None)))
    with pytest.raises(HTTPException) as forbidden:
        await ci.update_workflow_watch_config(new, None, actor, request, 7)
    assert forbidden.value.status_code == 403
    request.state.grants = builtin_permissions("super_admin")
    with pytest.raises(HTTPException) as conflict:
        await ci.update_workflow_watch_config(new, None, actor, request, 6)
    assert conflict.value.status_code == 409 and conflict.value.detail["before"] == 7
    save.assert_not_awaited()
    assert await ci.update_workflow_watch_config(new, None, actor, request, 7) == new


def test_analysis_read_does_not_grant_debug_or_public_sharing():
    request = SimpleNamespace(state=SimpleNamespace(grants={"ci.failure.read", "ci.failure.report"}))
    report = {
        "id": 1, "job_id": 1, "run_id": 2, "workflow_name": "w", "job_name": "j",
        "failure_date": datetime.now(UTC), "agent_trace": [{"step": 1}], "error_detail": "private",
        "share_token": "legacy", "report_file_path": "internal",
    }
    data = ci._analysis_view(request, report).model_dump()
    assert data["agent_trace"] is None and data["error_detail"] is None
    assert "share_token" not in data and "report_file_path" not in data
