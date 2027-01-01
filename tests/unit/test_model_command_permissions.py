"""Exercise field permissions through FastAPI, without a live database."""
import json
import os
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("JWT_SECRET", "testing-only-model-policy-contract-0123456789")

from api.deps import get_current_user, get_db
from api.main import create_app
from iam import guard
from model_sync.startup_commands import MASKED_COMMAND

MODELS = "/api/v1/models"
COMMANDS = {"main": {"standard": {"A3": "sample command"}}}


@pytest.fixture
def model_api(monkeypatch):
    app = create_app()
    now = datetime.now(UTC)
    actor = SimpleNamespace(id=1, role="admin", username="operator", is_active=True)
    grants = []
    model = SimpleNamespace(
        id=7, model_name="sample", status="active", series="original", config_yaml="model_name: sample",
        created_at=now, updated_at=now, official_doc_url=None, startup_commands=json.dumps(COMMANDS),
    )
    result = MagicMock()
    result.scalars.return_value.all.return_value = [model]
    result.scalar_one_or_none.return_value = model
    db = SimpleNamespace(
        execute=AsyncMock(return_value=result), add=MagicMock(), commit=AsyncMock(), refresh=AsyncMock()
    )
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: actor
    monkeypatch.setattr(guard, "get_current_user", AsyncMock(return_value=actor))
    monkeypatch.setattr(guard, "effective_access", AsyncMock(return_value={
        "permissions": grants, "authorization_version": "v1",
    }))
    client = TestClient(app, headers={"Authorization": "Bearer unit-test"})
    return client, grants, model, db


def test_commands_not_in_basic_model_or_board_responses(model_api):
    client, grants, _, _ = model_api
    grants.append("config.model.read")
    assert client.get(MODELS).status_code == 403
    assert client.get(f"{MODELS}/7/reports").status_code == 403
    board = client.get(f"{MODELS}/board/configs")
    assert board.status_code == 200
    assert board.json()[0]["model_name"] == "sample"
    assert "startup_commands" not in board.json()[0]
    assert "config_yaml" not in board.json()[0]
    grants.append("model.read")
    assert client.get(f"{MODELS}/7/startup-commands").status_code == 403
    assert "startup_commands" not in client.get(MODELS).json()[0]
    assert "startup_commands" not in client.get(f"{MODELS}/7").json()
    assert "config_yaml" not in client.get(MODELS).json()[0]
    assert "config_yaml" not in client.get(f"{MODELS}/7").json()
    grants.append("model.commands")
    assert client.get(f"{MODELS}/7/startup-commands").json() == COMMANDS
    assert client.get(MODELS).json()[0]["startup_commands"] == COMMANDS
    assert client.get(f"{MODELS}/board/configs").json()[0]["startup_commands"] == COMMANDS
    assert client.get(f"{MODELS}/7").json()["startup_commands"] == COMMANDS


def test_model_edit_cannot_read_replace_or_clear_commands(model_api):
    client, grants, model, db = model_api
    grants.extend(["model.read", "model.edit"])
    for value in (None, {}, COMMANDS):
        payload = {"model_name": "sample", "series": "changed", "startup_commands": value}
        assert client.post(MODELS, json=payload).status_code == 403
        assert client.put(f"{MODELS}/7", json=payload).status_code == 403
    for yaml in (None, "", "model_name: changed"):
        payload = {"model_name": "sample", "config_yaml": yaml}
        assert client.post(MODELS, json=payload).status_code == 403
        assert client.put(f"{MODELS}/7", json=payload).status_code == 403
    db.commit.assert_not_awaited()
    assert model.series == "original"
    edited = client.put(f"{MODELS}/7", json={"series": "changed"})
    assert edited.status_code == 200
    assert edited.json()["series"] == "changed"
    assert "startup_commands" not in edited.json()
    assert "config_yaml" not in edited.json()
    assert json.loads(model.startup_commands) == COMMANDS
    grants.append("model.commands")
    assert client.put(f"{MODELS}/7", json={"startup_commands": None}).status_code == 403


def test_authorized_command_write_is_independent_of_read(model_api):
    client, grants, model, db = model_api
    grants.extend(["model.read", "model.commands_edit"])
    path = f"{MODELS}/7"
    assert client.get(f"{path}/startup-commands").status_code == 403
    grants.append("model.edit")
    edited = client.put(path, json={"startup_commands": COMMANDS})
    assert edited.status_code == 200
    assert "startup_commands" not in edited.json()
    assert json.loads(model.startup_commands) == COMMANDS
    grants.append("model.commands")
    db.execute.return_value.scalar_one_or_none.return_value = None

    async def refresh(created):
        created.id = 8
        created.created_at = created.updated_at = datetime.now(UTC)
        created.status = "active"

    db.refresh.side_effect = refresh
    created = client.post(MODELS, json={"model_name": "other", "startup_commands": COMMANDS})
    assert created.status_code == 201
    assert created.json()["startup_commands"] == COMMANDS


def test_sensitive_commands_are_masked_per_device_and_cannot_overwrite_originals(model_api):
    client, grants, model, db = model_api
    grants.extend(["config.model.read", "model.read", "model.edit", "model.commands"])
    normal = "vllm serve sample --tokenizer-mode auto --max-num-batched-tokens 1024"
    commands = {"main": {"standard": {
        "A2": normal,
        "A3": "vllm serve sample --api-key secret-value",
        "A5": "export HF_TOKEN=secret-value; vllm serve sample",
        "A3-560T": "PASSWORD=secret-value vllm serve sample",
        "CPU": "vllm serve https://user:secret-value@example.org/model",
    }}}
    model.startup_commands = json.dumps(commands)
    path = f"{MODELS}/7"
    masked = client.get(f"{path}/startup-commands").json()
    assert masked["main"]["standard"] == {
        "A2": normal, "A3": MASKED_COMMAND, "A5": MASKED_COMMAND, "A3-560T": MASKED_COMMAND, "CPU": MASKED_COMMAND,
    }
    for result in (
        client.get(MODELS).json()[0],
        client.get(f"{MODELS}/board/configs").json()[0],
        client.get(path).json(),
        client.put(path, json={"series": "updated"}).json(),
    ):
        assert result["startup_commands"] == masked
        assert "config_yaml" not in result

    grants.append("model.commands_edit")
    assert client.get(path).json()["config_yaml"] == model.config_yaml
    assert client.get(f"{path}/startup-commands").json() == commands
    assert client.get(f"{MODELS}/board/configs").json()[0]["startup_commands"] == commands
    assert client.put(path, json={"startup_commands": masked}).status_code == 422
    assert json.loads(model.startup_commands) == commands
    db.commit.assert_awaited_once()


def test_config_yaml_update_requires_command_edit_grant(model_api):
    client, grants, _model, _ = model_api
    grants.extend(["model.read", "model.edit", "model.commands", "model.commands_edit"])
    updated = client.put(f"{MODELS}/7", json={"config_yaml": "model_name: new"})
    assert updated.status_code == 200
    assert updated.json()["config_yaml"] == "model_name: new"
