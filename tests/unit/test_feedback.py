"""用户意见反馈 API（无标题直填 + 图片附件）与 IAM 权限控制单元测试。"""
from __future__ import annotations

import os
from unittest.mock import AsyncMock

os.environ.setdefault("JWT_SECRET", "test-secret-for-feedback-unit-tests-0123456789")

import pytest
import pytest_asyncio
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from api.deps import get_current_user, get_db
from api.v1 import feedback as feedback_api
from iam import guard
from iam.catalog import ROUTE_PERMISSIONS, builtin_permissions
from infrastructure.core.security import hash_password
from infrastructure.persistence.models import Base, User, UserFeedback, UserFeedbackAttachment

# Minimal valid 1x1 PNG binary
_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc`\x00\x00"
    b"\x00\x02\x00\x01\xe2!\xbc3\x00\x00\x00\x00IEND\xaeB`\x82"
)


class _AsyncSessionShim:
    """Thin async adapter over stdlib sqlite3 SQLAlchemy Session for unit tests."""

    def __init__(self, sync_session: Session):
        self._s = sync_session

    def add(self, instance):
        self._s.add(instance)

    async def execute(self, statement, params=None):
        return self._s.execute(statement, params or {})

    async def get(self, entity, ident):
        return self._s.get(entity, ident)

    async def delete(self, instance):
        self._s.delete(instance)

    async def flush(self):
        self._s.flush()

    async def commit(self):
        self._s.commit()

    async def rollback(self):
        self._s.rollback()

    async def refresh(self, instance):
        self._s.refresh(instance)


@pytest_asyncio.fixture
async def feedback_env(monkeypatch):
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(
        engine,
        tables=[User.__table__, UserFeedback.__table__, UserFeedbackAttachment.__table__],
    )
    SessionFactory = sessionmaker(bind=engine, expire_on_commit=False)

    seed = SessionFactory()
    alice = User(
        username="alice",
        email="alice@example.invalid",
        password_hash=hash_password("AlicePass123!"),
        role="user",
        is_active=True,
    )
    bob = User(
        username="bob",
        email="bob@example.invalid",
        password_hash=hash_password("BobPass123!"),
        role="user",
        is_active=True,
    )
    admin = User(
        username="ops_admin",
        email="admin@example.invalid",
        password_hash=hash_password("AdminPass123!"),
        role="admin",
        is_active=True,
    )
    seed.add_all([alice, bob, admin])
    seed.commit()
    seed.refresh(alice)
    seed.refresh(bob)
    seed.refresh(admin)
    seed.close()

    active_actor = {"user": alice, "admin_grants": set()}

    async def _override_get_db():
        s = SessionFactory()
        try:
            yield _AsyncSessionShim(s)
        finally:
            s.close()

    async def _mock_guard_get_current_user(*_args, **_kwargs):
        return active_actor["user"]

    async def _override_get_current_user():
        return active_actor["user"]

    async def _mock_effective_access(_db, user):
        return {
            "permissions": sorted(builtin_permissions(user.role) | (
                active_actor["admin_grants"] if user.id == admin.id else set()
            )),
            "authorization_version": "v1",
        }

    monkeypatch.setattr(guard, "get_current_user", _mock_guard_get_current_user)
    monkeypatch.setattr(guard, "effective_access", AsyncMock(side_effect=_mock_effective_access))

    app = FastAPI(dependencies=[Depends(guard.authorize_request)])
    app.include_router(feedback_api.router, prefix="/api/v1/feedback")
    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_current_user] = _override_get_current_user

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://testserver",
        headers={"Authorization": "Bearer unit-test-token"},
    ) as client:
        yield {
            "client": client,
            "actor": active_actor,
            "alice": alice,
            "bob": bob,
            "admin": admin,
        }

    engine.dispose()


@pytest.mark.asyncio
async def test_submit_without_title_with_images_and_attachment_isolation(feedback_env):
    client = feedback_env["client"]
    actor = feedback_env["actor"]

    # Rejects too-short content
    bad = await client.post(
        "/api/v1/feedback",
        data={"category": "feature", "content": "  1234  "},
    )
    assert bad.status_code == 422

    # Rejects SVG/non-image payloads even if extension says .png
    bad_img = await client.post(
        "/api/v1/feedback",
        data={"category": "bug", "content": "上传恶意伪装 SVG 文件测试拦截"},
        files=[("images", ("evil.png", b"<svg onload=alert(1)></svg>", "image/png"))],
    )
    assert bad_img.status_code == 422

    # Rejects > 4 images
    too_many = await client.post(
        "/api/v1/feedback",
        data={"category": "ux", "content": "上传超过 4 张截图时应拒绝"},
        files=[("images", (f"shot{i}.png", _TINY_PNG, "image/png")) for i in range(5)],
    )
    assert too_many.status_code == 422

    # Alice submits directly without a title, with 1 PNG screenshot
    res = await client.post(
        "/api/v1/feedback",
        data={
            "category": "ux",
            "content": "  每次刷新页面都要重新选 releases 分支，希望默认记住。\n第二行补充说明。",
            "page_path": "/ci/workflow-status?branch=main",
            "page_title": "研发交付 / Nightly 冒烟 / Workflow 状态",
            "client_info": "Chrome 132 · Windows · 1920×1080",
        },
        files=[("images", ("branch screenshot.png", _TINY_PNG, "image/png"))],
    )
    assert res.status_code == 201
    created = res.json()
    assert created["username"] == "alice"
    assert created["category"] == "ux"
    assert created["title"] == "每次刷新页面都要重新选 releases 分支，希望默认记住。"
    assert created["status"] == "pending"
    assert len(created["attachments"]) == 1
    att_id = created["attachments"][0]["id"]
    assert created["attachments"][0]["content_type"] == "image/png"
    assert created["attachments"][0]["size_bytes"] == len(_TINY_PNG)

    # Alice sees her own item + can download her own attachment
    mine_alice = await client.get("/api/v1/feedback/mine")
    assert mine_alice.status_code == 200
    assert mine_alice.json()["items"][0]["attachments"][0]["id"] == att_id

    att_alice = await client.get(f"/api/v1/feedback/attachments/{att_id}")
    assert att_alice.status_code == 200
    assert att_alice.headers["content-type"] == "image/png"
    assert att_alice.headers["x-content-type-options"] == "nosniff"
    assert att_alice.content == _TINY_PNG

    # Bob cannot read Alice's attachment (403) or admin endpoints (403)
    actor["user"] = feedback_env["bob"]
    assert (await client.get(f"/api/v1/feedback/attachments/{att_id}")).status_code == 403
    assert (await client.get("/api/v1/feedback")).status_code == 403
    assert (
        await client.patch(f"/api/v1/feedback/{created['id']}", json={"status": "adopted"})
    ).status_code == 403

    # Admin CAN read Alice's attachment
    actor["user"] = feedback_env["admin"]
    assert (await client.get(f"/api/v1/feedback/attachments/{att_id}")).status_code == 403
    actor["admin_grants"].add("feedback.read")
    att_admin = await client.get(f"/api/v1/feedback/attachments/{att_id}")
    assert att_admin.status_code == 200
    assert att_admin.content == _TINY_PNG


@pytest.mark.asyncio
async def test_admin_manage_filter_reply_and_delete(feedback_env):
    client = feedback_env["client"]
    actor = feedback_env["actor"]

    first = (
        await client.post(
            "/api/v1/feedback",
            data={
                "category": "feature",
                "content": "希望一键复制 Markdown 格式的周报摘要。",
                "page_path": "/ci/daily-report",
            },
        )
    ).json()

    actor["user"] = feedback_env["bob"]
    second = (
        await client.post(
            "/api/v1/feedback",
            data={
                "category": "bug",
                "content": "当筛选范围超过 30 天时导出请求偶发超时。",
                "page_path": "/ci/daily-failure",
            },
            files=[("images", ("timeout.png", _TINY_PNG, "image/png"))],
        )
    ).json()
    second_att_id = second["attachments"][0]["id"]

    # Switch to admin
    actor["user"] = feedback_env["admin"]
    assert (await client.get("/api/v1/feedback")).status_code == 403
    actor["admin_grants"].add("feedback.read")
    listing = await client.get("/api/v1/feedback")
    assert listing.status_code == 200
    data = listing.json()
    assert data["total"] == 2
    assert data["status_counts"]["pending"] == 2

    filtered = await client.get("/api/v1/feedback", params={"category": "bug", "search": "超时"})
    assert filtered.status_code == 200
    assert filtered.json()["total"] == 1
    assert filtered.json()["items"][0]["id"] == second["id"]

    assert (await client.patch(f"/api/v1/feedback/{first['id']}", json={"status": "adopted"})).status_code == 403
    actor["admin_grants"].add("feedback.reply")
    patched = await client.patch(
        f"/api/v1/feedback/{first['id']}",
        json={"status": "adopted", "admin_reply": "已纳入下周迭代排期，感谢建议！"},
    )
    assert patched.status_code == 200
    assert patched.json()["status"] == "adopted"
    assert patched.json()["replied_by_username"] == "ops_admin"

    # Alice sees updated status & reply
    actor["user"] = feedback_env["alice"]
    alice_mine = await client.get("/api/v1/feedback/mine")
    assert alice_mine.json()["items"][0]["admin_reply"] == "已纳入下周迭代排期，感谢建议！"

    # Admin deletes second item (cascades attachment)
    actor["user"] = feedback_env["admin"]
    assert (await client.delete(f"/api/v1/feedback/{second['id']}")).status_code == 403
    actor["admin_grants"] = {"feedback.read", "feedback.delete"}
    deleted = await client.delete(f"/api/v1/feedback/{second['id']}")
    assert deleted.status_code == 200
    assert (await client.get(f"/api/v1/feedback/{second['id']}")).status_code == 404
    assert (await client.get(f"/api/v1/feedback/attachments/{second_att_id}")).status_code == 404


def test_feedback_routes_registered_in_iam_catalog():
    assert ROUTE_PERMISSIONS["POST /api/v1/feedback"] == "self.feedback"
    assert ROUTE_PERMISSIONS["GET /api/v1/feedback/mine"] == "self.feedback"
    assert ROUTE_PERMISSIONS["GET /api/v1/feedback/attachments/{attachment_id}"] == "self.feedback"
    assert ROUTE_PERMISSIONS["GET /api/v1/feedback"] == "feedback.read"
    assert ROUTE_PERMISSIONS["GET /api/v1/feedback/{feedback_id}"] == "feedback.read"
    assert ROUTE_PERMISSIONS["PATCH /api/v1/feedback/{feedback_id}"] == "feedback.reply"
    assert ROUTE_PERMISSIONS["DELETE /api/v1/feedback/{feedback_id}"] == "feedback.delete"
    actions = {"feedback.read", "feedback.reply", "feedback.delete"}
    assert actions <= builtin_permissions("super_admin")
    assert not actions & builtin_permissions("admin")
    assert not actions & builtin_permissions("user")
