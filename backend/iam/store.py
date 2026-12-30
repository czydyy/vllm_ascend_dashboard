"""Resolve effective access from the current transaction, not JWT role claims."""

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from iam.catalog import PERMISSIONS, REQUIRED, builtin_permissions
from iam.models import AuthorizationAudit, CustomRole, UserGrantVersion, UserRole
from infrastructure.persistence.models import ActionsModulePermission, User

BUILTIN_ROLES = {"super_admin": "超级管理员", "admin": "管理员", "user": "社区成员"}
EDITABLE_BUILTINS = {"admin", "user"}


def delegable_permissions(codes: list[str], *, admin: bool = False, custom: bool = False) -> set[str]:
    """Revalidate stored grants against the current catalog and all transitive dependencies."""
    levels = {"O", "D"}
    if admin:
        levels.add("M")
    if admin or custom:
        levels.add("G")
    selected = {key for key in codes if key in PERMISSIONS and PERMISSIONS[key]["level"] in levels}
    return {key for key in selected if selected.issuperset(REQUIRED[key])}


def base_permissions(code: str, policy: CustomRole | None) -> set[str]:
    # An explicitly empty policy revokes the defaults; only an absent row uses them.
    if code in EDITABLE_BUILTINS and policy is not None:
        codes = policy.permissions
        # Only a saved admin policy could legitimately include the old
        # combined action. Translate it on read, never accept it on new writes.
        if code == "admin" and "feedback.manage" in codes:
            codes = [*codes, "feedback.reply", "feedback.delete"]
        return delegable_permissions(codes, admin=code == "admin")
    return builtin_permissions(code)


def fingerprint(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@dataclass
class Grants:
    user: User
    revision: int
    actions_permission: bool
    custom: list[CustomRole] = field(default_factory=list)
    expirations: dict[str, datetime | None] = field(default_factory=dict)
    policy: CustomRole | None = None

    def access(self) -> dict:
        user = self.user
        now = datetime.now(UTC).replace(tzinfo=None)
        valid = [r for r in self.custom if self.expirations.get(r.code) is None or self.expirations[r.code] > now]
        roles = [user.role, *sorted(role.code for role in valid)]
        permissions = set()
        if user.is_active and user.role in BUILTIN_ROLES:
            permissions.update(base_permissions(user.role, self.policy))
            for role in valid:
                permissions.update(delegable_permissions(role.permissions, custom=True))
        grants = {
            "roles": roles,
            "permissions": sorted(permissions),
            "actions_permission": self.actions_permission,
            "role_expirations": {k: dt.isoformat() + "Z" if dt else None for k, dt in self.expirations.items()},
        }
        grants["authorization_version"] = fingerprint([
            user.id, user.is_active, self.revision, grants, self.policy.version if self.policy else 0,
            sorted((r.id, r.version) for r in self.custom),
        ])
        return grants


async def load_grants(
    db: AsyncSession, user_id: int | None = None, *, lock: bool = False
) -> dict[int, Grants]:
    """One query for either a specific identity or all users in the management view."""
    policy = aliased(CustomRole)
    stmt = (
        select(User, UserGrantVersion.revision, ActionsModulePermission.id, CustomRole, UserRole.expires_at, policy)
        .select_from(User)
        .outerjoin(policy, (policy.code == User.role) & policy.code.in_(EDITABLE_BUILTINS))
        .outerjoin(UserGrantVersion, UserGrantVersion.user_id == User.id)
        .outerjoin(ActionsModulePermission, ActionsModulePermission.user_id == User.id)
        .outerjoin(UserRole, UserRole.user_id == User.id)
        .outerjoin(CustomRole, CustomRole.id == UserRole.role_id)
        .order_by(User.id)
        .execution_options(populate_existing=True)
    )
    if user_id is not None:
        stmt = stmt.where(User.id == user_id)
    if lock:
        stmt = stmt.with_for_update()
    result = {}
    for user, revision, action_id, role, expires_at, base in (await db.execute(stmt)).all():
        if user.id not in result:
            result[user.id] = Grants(user, revision or 0, action_id is not None, policy=base)
        if role is not None and role.code not in BUILTIN_ROLES:
            result[user.id].custom.append(role)
            result[user.id].expirations[role.code] = expires_at
    return result


async def effective_access(db: AsyncSession, user: User) -> dict:
    grants = (await load_grants(db, user.id)).get(user.id)
    if grants is None or not grants.user.is_active:
        raise HTTPException(401, "用户不存在或已被禁用")
    return grants.access()


async def name_retired(db: AsyncSession, name: str) -> bool:
    from iam.models import RetiredUsername

    stmt = select(RetiredUsername.username).where(
        RetiredUsername.username == name.strip().casefold()
    ).with_for_update()
    return (await db.execute(stmt)).scalar_one_or_none() is not None


async def audit(
    db: AsyncSession, actor_id: int, action: str, target: str,
    before: dict, after: dict, reason: str,
) -> None:
    """Persist alongside the caller's mutation. Neither commit nor suppress errors here."""
    db.add(AuthorizationAudit(
        actor_id=actor_id, action=action, target=target,
        before=before, after=after, reason=reason,
    ))


async def lock_administrators(db: AsyncSession, actor_id: int) -> dict[int, User]:
    # Current reads (not the initial auth snapshot) serialize concurrent demotions.
    rows = (await db.execute(
        select(User).where(User.role == "super_admin").order_by(User.id)
        .with_for_update().execution_options(populate_existing=True)
    )).scalars()
    active = {u.id: u for u in rows if u.is_active and u.role == "super_admin"}
    if actor_id not in active:
        raise HTTPException(403, "仅超级管理员可以修改授权")
    return active


async def guard_user_change(
    db: AsyncSession, actor_id: int, target_id: int, *, role: str | None = None,
    is_active: bool | None = None, deleting: bool = False,
) -> User:
    """Acquire the shared admin lock before a target row. Caller owns the transaction."""
    active = await lock_administrators(db, actor_id)
    if target_id in active and len(active) == 1 and (
        deleting or is_active is False or role not in {None, "super_admin"}
    ):
        raise HTTPException(409, "必须保留至少一名有效超级管理员")
    if actor_id == target_id:
        raise HTTPException(403, "不能修改自己的授权或账号状态")
    target = (await db.execute(
        select(User).where(User.id == target_id).with_for_update().execution_options(populate_existing=True)
    )).scalar_one_or_none()
    if target is None:
        raise HTTPException(404, "用户不存在")
    return target
