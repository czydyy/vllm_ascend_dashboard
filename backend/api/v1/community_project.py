"""Read-only community summaries for the public vLLM Ascend repository."""

import re
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import case, func, select

from api.deps import CurrentUser, DbSession
from api.v1 import issue_board
from api.v1.pr_pipeline import ScopedPipeline
from contracts.schemas.pr_pipeline import PRActivity, PRWorkQueue, PRWorkReason, PRWorkSortBy
from contributor_board.service import get_contributor_board_service
from infrastructure.persistence.models import PullRequest
from pr_pipeline.pr_pipeline_service import PRPipelineService
from pr_pipeline.work_queue import get_work_queue

router = APIRouter()

_OWNER = "vllm-project"
_REPO = "vllm-ascend"
_PUBLIC_REPO = f"{_OWNER}/{_REPO}"
_PUBLIC_PRS = (PullRequest.owner == _OWNER, PullRequest.repo == _REPO)


def _public_login(value: str | None) -> str | None:
    # Never substitute an email or a display name for a GitHub login.
    return value if value and re.fullmatch(r"[a-zA-Z0-9-]+(?:\[bot\])?", value) else None


class ContributorRow(BaseModel):
    author: str
    pr_count: int
    merged_count: int
    open_count: int


async def _contributor_activity(db: DbSession, *, limit: int | None = None):
    """Count PRs created in the last 30 days, grouped by public login."""
    count = func.count().label("pr_count")
    stmt = (
        select(
            PullRequest.author, count,
            func.sum(case((PullRequest.state == "merged", 1), else_=0)).label("merged_count"),
            func.sum(case((PullRequest.state == "open", 1), else_=0)).label("open_count"),
        )
        .where(*_PUBLIC_PRS, PullRequest.created_at >= datetime.now(UTC) - timedelta(days=30))
        .group_by(PullRequest.author)
        .order_by(count.desc(), PullRequest.author)
        .limit(limit)
    )
    return [
        ContributorRow.model_validate(row)
        for row in (await db.execute(stmt)).mappings() if _public_login(row["author"])
    ]


@router.get("/pull-requests/branches", response_model=list[str])
async def public_branches(db: DbSession, _: CurrentUser):
    return await PRPipelineService().get_branches(db, _OWNER, _REPO)


@router.get("/pull-requests/activity", response_model=PRActivity)
async def public_activity(db: DbSession, _: CurrentUser, pipeline: ScopedPipeline):
    return await pipeline.get_activity(db, _OWNER, _REPO)


@router.get("/pull-requests/work-queue", response_model=PRWorkQueue)
async def public_work_queue(
    db: DbSession,
    _: CurrentUser,
    base_branch: Annotated[list[str] | None, Query()] = None,
    reason: PRWorkReason | None = None,
    sort_by: PRWorkSortBy = Query(default="updated_desc"),
    search: str | None = Query(default=None, max_length=200),
    active_days: int | None = Query(default=None, ge=1, le=3650),
    exclude_conflicts: bool = Query(default=False),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    result = await get_work_queue(
        db,
        _OWNER,
        _REPO,
        base_branch,
        reason,
        page,
        page_size,
        sort_by=sort_by,
        search=search,
        active_days=active_days,
        exclude_conflicts=exclude_conflicts,
        allow_author_search=False,
    )
    queue = PRWorkQueue.model_validate(result)
    for item in queue.items:
        item.author = _public_login(item.author) or "—"
    return queue


@router.get("/contributors/distribution")
async def contributor_distribution(db: DbSession, _: CurrentUser):
    """Combine anonymized quadrant totals with public PR counts, never individual scores."""
    distribution = await get_contributor_board_service().get_quadrant_data(db)
    return {
        "quadrant_counts": distribution.quadrant_counts,
        "y_axis_type": distribution.y_axis_type,
        "activity": await _contributor_activity(db),
    }


def _check_public_project():
    if issue_board._repository() != _PUBLIC_REPO:
        raise HTTPException(403, "未配置公开仓库")


@router.get("/issues/overview")
async def issue_overview(user: CurrentUser, days: int = Query(90, ge=7, le=365)):
    _check_public_project()
    result = await issue_board.get_overview(user, days)
    if not result.get("available"):
        raise HTTPException(503, "公开 Issue 暂时不可用")
    return {key: result[key] for key in (
        "available", "repository", "days", "generated_at", "cached", "truncated", "totals",
        "period", "trend", "labels", "week_start", "today", "labels_weekly", "labels_daily",
    )}


@router.get("/issues/list")
async def issue_list(
    user: CurrentUser, state: Literal["all", "open", "closed"] = "all",
    label: str | None = Query(None, max_length=100), author: str | None = Query(None, max_length=100),
    keyword: str | None = Query(None, max_length=200), sort: Literal["created", "updated", "comments"] = "created",
    created_from: date | None = None, created_to: date | None = None,
    page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
):
    _check_public_project()
    if (author and not _public_login(author)) or (label and '"' in label) or (
        keyword and re.search(r'[:"]|\b(?:AND|OR|NOT)\b', keyword, re.I)
    ):
        raise HTTPException(422, "只支持当前仓库的普通搜索")
    result = await issue_board.list_issues(
        user, state, label, author, keyword, sort, created_from, created_to, page, page_size,
    )
    if not result.get("available"):
        raise HTTPException(503, "公开 Issue 暂时不可用")
    items = []
    for row in result["items"]:
        number = row["number"]
        if type(number) is not int or number <= 0 or row["html_url"] != f"https://github.com/{_PUBLIC_REPO}/issues/{number}":
            continue
        items.append({
            **{field: row[field] for field in ("number", "title", "state", "comments", "created_at",
                                               "updated_at", "closed_at", "labels", "html_url")},
            "author": _public_login(row["author"]), "assignees": [],
        })
    return {**{key: result[key] for key in ("available", "repository", "total", "page", "page_size", "truncated")},
            "items": items}
