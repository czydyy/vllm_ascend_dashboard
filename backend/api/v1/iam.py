"""Super-administrator policy management. Writes must match a recent preview."""

import hmac
import time
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError

from api.deps import CurrentSuperAdminUser, DbSession
from iam.catalog import PERMISSIONS
from iam.models import AuthorizationAudit, CustomRole, UserGrantVersion, UserRole
from iam.store import (
    BUILTIN_ROLES,
    EDITABLE_BUILTINS,
    Grants,
    audit,
    base_permissions,
    delegable_permissions,
    fingerprint,
    guard_user_change,
    load_grants,
    lock_administrators,
)
from infrastructure.core.config import settings
from infrastructure.persistence.models import ActionsModulePermission, User

router = APIRouter()


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    reason: str = Field(min_length=1, max_length=500)
    preview_token: str = Field(default="", max_length=100)


class RoleChange(Change):
    builtin: bool = Field(default=False, strict=True)
    code: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,47}$")
    name: str = Field(min_length=1, max_length=64)
    description: str = Field(default="", max_length=500)
    permissions: list[str] = Field(max_length=1000)
    version: int = Field(ge=0)
    remove: bool = False


class UserChange(Change):
    role: Literal["user", "admin", "super_admin"]
    roles: list[str] = Field(max_length=500)
    role_expirations: dict[str, AwareDatetime | None] = Field(default_factory=dict, max_length=500)
    actions_permission: bool = Field(strict=True)
    authorization_version: str = Field(min_length=1, max_length=64)


def _preview(
    request: Change, actor_id: int, target: str, before: dict, after: dict, members: list[int],
    *, apply: bool,
) -> dict:
    """Bind approval to the actor, request, target revision and exact set of affected users."""
    now = int(time.time())
    timestamp = request.preview_token.partition(".")[0] if apply else str(now)
    digest = fingerprint([
        "iam.preview.v1", timestamp, actor_id, target,
        request.model_dump(mode="json", exclude={"preview_token"}), before, after, sorted(members),
    ])
    mac = hmac.digest(settings.JWT_SECRET.encode(), digest.encode(), "sha256").hex()
    token = f"{timestamp}.{mac}"
    if apply and (
        not timestamp.isascii() or not timestamp.isdigit() or not 0 <= now - int(timestamp) <= 300
        or not hmac.compare_digest(request.preview_token.encode(), token.encode())
    ):
        raise HTTPException(409, "授权内容已变化或预览已过期，请重新预览")
    old, new = set(before.get("permissions", [])), set(after.get("permissions", []))
    result = {
        "added": sorted(new - old), "removed": sorted(old - new),
        "affected_users": len(members), "preview_token": token,
    }
    for key in ("role", "actions_permission", "role_expirations"):
        if key in after:
            result[key] = {"before": before[key], "after": after[key]}
    return result


async def _commit(db: DbSession) -> dict:
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "角色或成员信息已变更，请刷新后重试") from exc
    return {"ok": True}


@router.get("/permissions")
async def permission_list(current_user: CurrentSuperAdminUser):
    return {"items": list(PERMISSIONS.values())}


def _role_dict(role: CustomRole) -> dict:
    return {
        "code": role.code, "name": role.name, "description": role.description,
        "permissions": sorted(delegable_permissions(role.permissions, custom=True)), "version": role.version,
    }


def _builtin_dict(code: str, policy: CustomRole | None) -> dict:
    return {
        "code": code, "name": BUILTIN_ROLES[code], "description": "",
        "permissions": sorted(base_permissions(code, policy)), "version": policy.version if policy else 0,
    }


@router.get("/roles")
async def role_list(db: DbSession, current_user: CurrentSuperAdminUser):
    builtin_count = dict((await db.execute(select(User.role, func.count()).group_by(User.role))).all())
    members = dict((await db.execute(select(UserRole.role_id, func.count()).group_by(UserRole.role_id))).all())
    roles = (await db.execute(select(CustomRole).order_by(CustomRole.code))).scalars().all()
    policies = {role.code: role for role in roles if role.code in EDITABLE_BUILTINS}
    items = [
        {**_builtin_dict(code, policies.get(code)), "builtin": True, "user_count": builtin_count.get(code, 0)}
        for code in BUILTIN_ROLES
    ]
    for role in roles:
        if role.code not in BUILTIN_ROLES:
            items.append({**_role_dict(role), "builtin": False, "user_count": members.get(role.id, 0)})
    return {"items": items}


@router.get("/users")
async def user_list(db: DbSession, current_user: CurrentSuperAdminUser):
    return {"items": [
        {
            "id": grants.user.id, "username": grants.user.username, "role": grants.user.role,
            "is_active": bool(grants.user.is_active), **grants.access(),
        }
        for grants in (await load_grants(db)).values()
    ]}


@router.get("/audit")
async def audit_list(
    db: DbSession, current_user: CurrentSuperAdminUser,
    limit: int = Query(100, ge=1, le=500), before_id: int | None = Query(None, gt=0),
):
    stmt = select(AuthorizationAudit).order_by(AuthorizationAudit.id.desc()).limit(limit)
    if before_id:
        stmt = stmt.where(AuthorizationAudit.id < before_id)
    return {"items": [
        {
            "id": row.id, "actor_id": row.actor_id, "action": row.action,
            "target": row.target, "before": row.before, "after": row.after,
            "reason": row.reason, "created_at": row.created_at.replace(tzinfo=UTC),
        }
        for row in (await db.execute(stmt)).scalars()
    ]}


async def _change_role(db: DbSession, actor: User, request: RoleChange, *, apply: bool):
    if request.builtin:
        if (request.code not in EDITABLE_BUILTINS or request.remove
                or request.name != BUILTIN_ROLES[request.code] or request.description):
            raise HTTPException(403, "仅能调整管理员、社区成员的权限，不能修改内置角色信息")
    elif request.code in BUILTIN_ROLES or request.name in {"普通成员", *BUILTIN_ROLES.values()}:
        raise HTTPException(403, "不能将内置角色作为自定义角色操作")
    codes = set(request.permissions)
    if not request.remove and codes != delegable_permissions(
        request.permissions, admin=request.code == "admin", custom=not request.builtin,
    ):
        raise HTTPException(422, "存在不可委派的权限，或尚未选择依赖权限")

    if apply:
        await lock_administrators(db, actor.id)
    query = select(CustomRole).where(CustomRole.code == request.code).execution_options(populate_existing=True)
    role = (await db.execute(query.with_for_update() if apply else query)).scalar_one_or_none()
    if request.version != (role.version if role else 0) or (request.remove and not role):
        raise HTTPException(409, "角色版本已变化，请刷新后重试")
    members = []
    assignments = None
    if request.builtin:
        assignments = select(User.id).where(User.role == request.code)
        before = _builtin_dict(request.code, role)
        if codes == set(before["permissions"]):
            raise HTTPException(422, "授权范围没有变化，请先调整页面或操作权限")
    elif role:
        assignments = select(UserRole.user_id).where(UserRole.role_id == role.id)
        before = {**_role_dict(role), "id": role.id}
    else:
        before = {}
    if assignments is not None:
        members = list((await db.execute(assignments.with_for_update() if apply else assignments)).scalars())
        if request.remove and members:
            raise HTTPException(409, "该角色仍有成员，请先撤销成员授权")
        if actor.id in members:
            raise HTTPException(403, "不能修改自己持有的角色")
    after = {} if request.remove else {
        "code": request.code, "name": request.name, "description": request.description,
        "permissions": sorted(codes), "version": request.version + 1,
    }
    target = f"role:{request.code}"
    result = _preview(request, actor.id, target, before, after, members, apply=apply)
    if not apply:
        return result
    if request.remove:
        action = "role.delete"
        await db.delete(role)
    elif role:
        action = "role.update"
        role.name, role.description = request.name, request.description
        role.permissions, role.version = after["permissions"], after["version"]
    else:
        action = "role.update" if request.builtin else "role.create"
        db.add(CustomRole(**after))
    await audit(db, actor.id, action, target, before, after, request.reason)
    return await _commit(db)


@router.post("/roles/preview")
async def preview_role(request: RoleChange, db: DbSession, current_user: CurrentSuperAdminUser):
    return await _change_role(db, current_user, request, apply=False)


@router.put("/roles")
async def save_role(request: RoleChange, db: DbSession, current_user: CurrentSuperAdminUser):
    return await _change_role(db, current_user, request, apply=True)


async def _change_user(
    db: DbSession, actor: User, user_id: int, request: UserChange, *, apply: bool,
):
    user = await guard_user_change(db, actor.id, user_id, role=request.role)
    grants = (await load_grants(db, user_id, lock=True))[user_id]
    before = {"role": user.role, **grants.access()}
    if before["authorization_version"] != request.authorization_version:
        raise HTTPException(409, "用户授权版本已变化，请刷新后重试")
    selected = set(request.roles)
    if selected.intersection(BUILTIN_ROLES):
        raise HTTPException(422, "内置角色不能作为附加角色")
    if not selected.issuperset(request.role_expirations):
        raise HTTPException(422, "有效期只能设置在选中的自定义角色上")
    expirations = {key: grants.expirations.get(key) for key in selected}
    for key, dt in request.role_expirations.items():
        expires_at = dt.astimezone(UTC).replace(tzinfo=None, microsecond=0) if dt else None
        if expires_at and expires_at <= datetime.now(UTC).replace(tzinfo=None):
            raise HTTPException(422, "授权有效期须晚于当前时间")
        expirations[key] = expires_at
    custom = []
    if selected:
        custom = list((await db.execute(
            select(CustomRole).where(CustomRole.code.in_(selected)).order_by(CustomRole.id)
            .with_for_update().execution_options(populate_existing=True)
        )).scalars())
        if selected != {r.code for r in custom}:
            raise HTTPException(422, "附加角色必须为已有自定义角色")
    # Build an unpersisted projection so preview never mutates the target or autoflushes it.
    projected = User(id=user_id, role=request.role, is_active=user.is_active)
    policy = grants.policy if request.role == user.role else None
    if request.role != user.role and request.role in EDITABLE_BUILTINS:
        policy = (await db.execute(
            select(CustomRole).where(CustomRole.code == request.role)
            .with_for_update().execution_options(populate_existing=True)
        )).scalar_one_or_none()
    future = Grants(projected, grants.revision + 1, request.actions_permission, custom, expirations, policy=policy)
    after = {"role": request.role, **future.access()}
    target = f"user:{user_id}"
    result = _preview(request, actor.id, target, before, after, [user_id], apply=apply)
    if not apply:
        return result

    if user.role != request.role and "super_admin" in {user.role, request.role}:
        # A previously issued session must not turn into a privileged session.
        from iam.sessions import revoke_sessions
        await revoke_sessions(db, user.id)
    user.role = request.role
    if grants.revision:
        await db.execute(
            update(UserGrantVersion).where(UserGrantVersion.user_id == user_id).values(revision=future.revision)
        )
    else:
        db.add(UserGrantVersion(user_id=user_id, revision=future.revision))
    old_roles, new_roles = {r.id for r in grants.custom}, {r.id for r in custom}
    if old_roles - new_roles:
        await db.execute(delete(UserRole).where(
            UserRole.user_id == user_id, UserRole.role_id.in_(old_roles - new_roles)
        ))
    for role in custom:
        expires_at = expirations[role.code]
        if role.id not in old_roles:
            db.add(UserRole(user_id=user_id, role_id=role.id, expires_at=expires_at))
        elif expires_at != grants.expirations[role.code]:
            await db.execute(update(UserRole).where(
                UserRole.user_id == user_id, UserRole.role_id == role.id,
            ).values(expires_at=expires_at))
    if request.actions_permission and not grants.actions_permission:
        db.add(ActionsModulePermission(user_id=user_id, granted_by=actor.username))
    elif grants.actions_permission and not request.actions_permission:
        await db.execute(delete(ActionsModulePermission).where(ActionsModulePermission.user_id == user_id))
    await audit(db, actor.id, "user.grants", target, before, after, request.reason)
    return await _commit(db)


@router.post("/users/{user_id}/preview")
async def preview_user(
    user_id: int, request: UserChange, db: DbSession, current_user: CurrentSuperAdminUser,
):
    return await _change_user(db, current_user, user_id, request, apply=False)


@router.put("/users/{user_id}/roles")
async def save_user(
    user_id: int, request: UserChange, db: DbSession, current_user: CurrentSuperAdminUser,
):
    return await _change_user(db, current_user, user_id, request, apply=True)
