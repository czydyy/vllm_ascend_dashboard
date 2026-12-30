"""Exercise CI watch configuration through the route guard and field-level checks."""

import os
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("JWT_SECRET", "testing-only-ci-watch-permissions-123456789")

from api.deps import get_current_user, get_db
from api.v1 import ci
from iam import guard
from services import ci_agent_config

WATCH = "/api/v1/ci/workflow-watch-config"
A = {"id": "a", "workflowFile": "a.yaml"}
B = {"id": "b", "workflowFile": "b.yaml"}
C = {"id": "c", "workflowFile": "c.yaml"}


@pytest.fixture
def watch(monkeypatch):
    actor = SimpleNamespace(id=1, username="operator", role="super_admin", is_active=True)

    async def authenticated_user(*args, request):
        request.state.auth_time = int(time.time())
        return actor

    grants = {"ci.config.read", "ci.config.watch"}
    access = {"permissions": grants, "authorization_version": "test"}
    monkeypatch.setattr(guard, "get_current_user", authenticated_user)
    monkeypatch.setattr(guard, "effective_access", AsyncMock(return_value=access))
    config = ci.WorkflowWatchConfigSchema(defaultRepository="owner/repo", rules=[A, B])
    save = AsyncMock(return_value=config)
    fetch = AsyncMock(return_value=("Workflow", []))
    monkeypatch.setattr(ci, "get_watch_config", AsyncMock(return_value=config))
    monkeypatch.setattr(ci, "save_watch_config", save)
    monkeypatch.setattr(ci, "fetch_workflow_yaml_inputs", fetch)

    app = FastAPI()
    app.include_router(ci.router, prefix="/api/v1/ci", dependencies=[Depends(guard.authorize_request)])
    app.dependency_overrides[get_db] = lambda: None
    app.dependency_overrides[get_current_user] = lambda: actor
    with TestClient(app, headers={"Authorization": "Bearer test"}) as client:
        yield client, grants, save, fetch


def test_general_settings_can_round_trip_without_rule_access(watch):
    client, grants, save, _ = watch
    payload = client.get(WATCH).json()
    payload["syncIntervalMinutes"] = 5
    grants.remove("ci.config.watch")
    assert client.put(WATCH, json=payload).status_code == 403
    save.assert_not_awaited()
    grants.add("ci.config.watch")
    assert client.put(WATCH, json=payload).status_code == 200
    save.assert_awaited_once()
    assert save.await_args.args[1].syncIntervalMinutes == 5


@pytest.mark.parametrize(("change", "needed"), [
    ({"rules": [A, B, C]}, {"edit"}),
    ({"rules": [B, A]}, {"edit"}),
    ({"rules": [{**A, "enabled": False}, B]}, {"edit"}),
    ({"rules": [{**A, "trackingRules": [{"branchName": "other"}]}, B]}, {"edit"}),
    ({"filterEnabled": True}, {"edit"}),
    ({"rules": [B]}, {"delete"}),
    ({"rules": []}, {"delete"}),
    ({"rules": [B, C]}, {"delete", "edit"}),
    ({"rules": [{**B, "trackFailures": False}]}, {"delete", "edit"}),
])
def test_whole_config_write_checks_each_rule_change(watch, change, needed):
    client, grants, save, _ = watch
    payload = {**client.get(WATCH).json(), **change}
    grants.update({"ci.config.delete", "ci.config.edit"})
    for permission in needed:
        grants.remove(f"ci.config.{permission}")
        assert client.put(WATCH, json=payload).status_code == 403
        grants.add(f"ci.config.{permission}")
    save.assert_not_awaited()
    grants -= {f"ci.config.{p}" for p in {"delete", "edit"} - needed}
    assert client.put(WATCH, json=payload).status_code == 200
    save.assert_awaited_once()


@pytest.mark.parametrize("rule_id", ["a", " a ", " "])
def test_invalid_rule_ids_do_not_reach_storage(watch, rule_id):
    client, grants, save, _ = watch
    grants.update({"ci.config.delete", "ci.config.edit"})
    response = client.put(WATCH, json={"rules": [A, {**B, "id": rule_id}]})
    assert response.status_code == 422
    save.assert_not_awaited()


def test_yaml_lookup_requires_watch_and_edit_before_contacting_github(watch):
    client, grants, _, fetch = watch
    url = WATCH + "/workflow-inputs?workflow_file=a.yaml"
    assert client.get(url).status_code == 403
    grants.add("ci.config.edit")
    grants.remove("ci.config.watch")
    assert client.get(url).status_code == 403
    fetch.assert_not_awaited()
    grants.add("ci.config.watch")
    assert client.get(url).status_code == 200
    fetch.assert_awaited_once_with(None, "owner/repo", "a.yaml", "main")


@pytest.mark.parametrize("enabled", [True, False])
def test_model_update_cannot_change_automatic_analysis_without_permission(
    watch, monkeypatch, enabled,
):
    client, grants, _, _ = watch
    grants.update({"ci.config.model_view", "ci.config.model_manage"})
    config = ci_agent_config.CIAgentConfigResponse(automatic=enabled)
    save = AsyncMock(return_value=config)
    monkeypatch.setattr(ci_agent_config, "get_ci_agent_config", AsyncMock(return_value=config))
    monkeypatch.setattr(ci_agent_config, "save_ci_agent_config", save)
    url = "/api/v1/ci/agent-config"
    assert client.put(url, json={"automatic": not enabled}).status_code == 403
    save.assert_not_awaited()
    for payload in [{"model": "other"}, {"model": "other", "automatic": enabled}]:
        assert client.put(url, json=payload).status_code == 200
        assert save.await_args.args[1].automatic is enabled
    grants.add("ci.config.auto_analysis")
    assert client.put(url, json={"automatic": not enabled}).status_code == 200
    assert save.await_args.args[1].automatic is not enabled


OWNERS = "/api/v1/job-owners"


def test_retired_board_grants_cannot_read_contacts_or_change_watch_rules(watch):
    client, grants, save, _ = watch
    grants.clear()
    grants.update({
        "config.ci.read", "config.ci.edit", "config.ci.delete",
        "config.ci.workflow_edit", "config.ci.workflow_delete",
    })
    assert client.get(WATCH).status_code == 403
    assert client.put(WATCH, json={"rules": []}).status_code == 403
    assert client.get(OWNERS, params={"workflow_name": "Example"}).status_code == 404
    save.assert_not_awaited()


def test_retired_job_contact_grant_cannot_change_rules_or_trigger_history_analysis(watch, monkeypatch):
    client, grants, save, _ = watch
    grants.update({"ci.workflow.read", "ci.workflow.owners", "config.ci.workflow_edit"})
    payload = client.get(WATCH).json()
    assert client.put(WATCH, json={**payload, "rules": [A, B, C]}).status_code == 403
    assert client.put(WATCH, json={**payload, "rules": []}).status_code == 403
    monkeypatch.setattr(ci_agent_config, "get_ci_auto_analysis_state", AsyncMock(return_value=(True, None)))
    extended = {**payload, "syncDaysBack": payload["syncDaysBack"] + 1}
    assert client.put(WATCH, json=extended).status_code == 403
    grants.add("ci.config.auto_analysis")
    assert client.put(WATCH, json=extended).status_code == 409
    save.assert_not_awaited()
    assert client.put(WATCH, params={"confirm_history_from": payload["syncDaysBack"]}, json=extended).status_code == 200
    save.assert_awaited_once()


@pytest.mark.parametrize("path", [OWNERS, f"{OWNERS}/jobs/runs"])
def test_retired_contacts_and_job_history_stay_unavailable_with_stale_grants(watch, path):
    client, grants, _, _ = watch
    grants.update({"ci.workflow.read", "ci.workflow.owners"})
    assert not guard.allows(grants, "ci.workflow.owners")
    assert client.get(path, params={"workflow_name": "Example", "job_name": "Test"}).status_code == 404
