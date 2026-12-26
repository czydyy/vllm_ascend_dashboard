"""Configuration readers expose status only; IVR still accepts the intended credential."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from infrastructure.core.config import settings
from infrastructure.persistence.models import ProjectDashboardConfig
from notifications.ivr import IvrService
from notifications.policy import get_policy_config
from notifications.voice import get_public_voice_config, save_voice_config


def _db_with_config(key, **values):
    row = ProjectDashboardConfig(config_key=key, config_value=values)
    result = SimpleNamespace(scalar_one_or_none=lambda: row)
    return SimpleNamespace(execute=AsyncMock(return_value=result), flush=AsyncMock()), row


@pytest.mark.asyncio
async def test_voice_token_rotation_is_write_only_and_empty_input_retains_previous(monkeypatch):
    monkeypatch.setattr(settings, "KUBECONFIG_ENCRYPTION_KEY", "test-notification-key")
    db, row = _db_with_config("voice_config", enabled=True, ivr_enabled=True, callback_token="legacy")
    ivr = IvrService(db)
    for response in [await get_public_voice_config(db), await save_voice_config(db, {"callback_token": " "})]:
        assert response["callback_token_set"] is True
        assert "callback_token" not in response
        assert "legacy" not in str(response)
    # Empty events stop after token validation without executing actions.
    assert "call_id" in (await ivr.handle_callback({}, "legacy"))["message"]
    changed = await save_voice_config(db, {"callback_token": "replacement"})
    assert changed["callback_token_set"] is True
    assert "replacement" not in str(changed)
    assert "callback_token_encrypted" not in changed
    assert "replacement" not in str(row.config_value)
    await save_voice_config(db, {"callback_token": None})
    assert "校验失败" in (await ivr.handle_callback({}, "legacy"))["message"]
    assert "call_id" in (await ivr.handle_callback({}, "replacement"))["message"]
    monkeypatch.setattr(settings, "KUBECONFIG_ENCRYPTION_KEY", "wrong-key")
    assert (await get_public_voice_config(db))["callback_token_set"] is False
    encrypted = row.config_value["callback_token_encrypted"]
    assert "校验失败" in (await ivr.handle_callback({}, encrypted))["message"]


@pytest.mark.asyncio
async def test_notification_policy_only_returns_known_fields():
    db, _ = _db_with_config("notification_policy_config", cooldown_minutes=5, future_private_value="hidden")
    response = await get_policy_config(db)
    assert response["cooldown_minutes"] == 5
    assert "future_private_value" not in response
