"""Trigger credentials remain restricted to super-admin credential grants."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi import FastAPI

from api.deps import get_current_user
from api.v1.daily_pipeline import router
from infrastructure.db.base import get_db


@pytest.mark.asyncio
async def test_admin_can_edit_schedule_but_not_replace_github_token():
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=1, role="admin")
    app.dependency_overrides[get_db] = lambda: SimpleNamespace()
    with patch("api.v1.daily_pipeline.save_trigger_config", AsyncMock(return_value={})) as save:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            url = "/daily-pipeline/trigger-config"
            assert (await client.put(url, json={"cron": None, "githubToken": "secret"})).status_code == 403
            save.assert_not_awaited()
            assert (await client.put(url, json={"cron": None, "githubToken": ""})).status_code == 200
            save.assert_awaited_once()
