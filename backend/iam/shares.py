"""Explicit report capabilities. Old implicit report IDs/tokens do not authorize access."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import token_urlsafe
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, StrictBool
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from iam.models import ReportShare
from iam.store import audit
from infrastructure.persistence.models import ContributorAIReport, JobFailureAnalysis, User

Kind = Literal["ci", "contributor"]


class ShareOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allow_download: StrictBool = False


async def issue_share(db: AsyncSession, actor: User, kind: Kind, report_id: int, options: ShareOptions):
    model = JobFailureAnalysis if kind == "ci" else ContributorAIReport
    record = await db.get(model, report_id, with_for_update=True)
    if record is None:
        raise HTTPException(404, "报告不存在")
    if kind == "ci" and record.analysis_status not in {"completed", "reused"}:
        raise HTTPException(409, "分析尚未完成")
    token = token_urlsafe(32)
    expiry = datetime.now(UTC) + timedelta(hours=24)
    target = f"{kind}:{report_id}"
    db.add(ReportShare(
        token_hash=sha256(token.encode()).hexdigest(), target=target, actor_id=actor.id,
        allow_download=options.allow_download, expires_at=expiry.replace(tzinfo=None),
    ))
    info = {"allow_download": options.allow_download, "expires_at": expiry.isoformat()}
    await audit(db, actor.id, "share.create", target, {}, info, "创建 24 小时报告分享")
    await db.commit()
    return {**info, "share_token": token}


async def revoke_shares(db: AsyncSession, actor: User, kind: Kind, report_id: int):
    target = f"{kind}:{report_id}"
    await db.execute(delete(ReportShare).where(ReportShare.target == target))
    await audit(db, actor.id, "share.revoke", target, {}, {}, "撤销报告的全部分享")
    await db.commit()
    return {"revoked": True}


async def resolve_share(db: AsyncSession, kind: Kind, token: str, *, download: bool = False) -> tuple[int, bool]:
    share = await db.scalar(
        select(ReportShare).join(User, User.id == ReportShare.actor_id).where(
            ReportShare.token_hash == sha256(token.encode()).hexdigest(),
            ReportShare.expires_at > datetime.now(UTC).replace(tzinfo=None),
            User.is_active.is_(True),
            User.role == "super_admin",
        )
    )
    if not share or not share.target.startswith(f"{kind}:"):
        raise HTTPException(404, "分享链接不存在或已过期")
    if download and not share.allow_download:
        raise HTTPException(403, "此链接仅可在线阅读")
    return int(share.target.split(":")[1]), share.allow_download
