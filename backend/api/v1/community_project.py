"""Read-only community summaries for the public vLLM Ascend repository."""

import asyncio
import re
import time
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, HTTPException, Query
from pydantic import AfterValidator, BaseModel
from sqlalchemy import case, func, select

from api.deps import CurrentUser, DbSession
from api.v1 import issue_board
from api.v1.pr_pipeline import ScopedPipeline
from contracts.schemas.pr_pipeline import PRActivity, PRWorkQueue, PRWorkReason, PRWorkSortBy
from contributor_board.service import get_contributor_board_service
from infrastructure.clients.github_http import GITHUB_API_URL, GitHubAsyncClient
from infrastructure.core.github_credentials import global_github_credential
from infrastructure.persistence.models import PullRequest
from pr_pipeline.pr_pipeline_service import PRPipelineService
from pr_pipeline.work_queue import get_work_queue

router = APIRouter()

_OWNER = "vllm-project"
_REPO = "vllm-ascend"
_PUBLIC_REPO = f"{_OWNER}/{_REPO}"
_PUBLIC_PRS = (PullRequest.owner == _OWNER, PullRequest.repo == _REPO)
_PR_FIELDS = (PullRequest.pr_number, PullRequest.title, PullRequest.author, PullRequest.base_branch)


def _public_login(value: str | None) -> str | None:
    # Never substitute an email or a display name for a GitHub login.
    return value if value and re.fullmatch(r"[a-zA-Z0-9-]+(?:\[bot\])?", value) else None


PublicLogin = Annotated[str | None, AfterValidator(_public_login)]


class PullRequestRow(BaseModel):
    pr_number: int
    title: str
    author: PublicLogin
    base_branch: str | None
    state: str
    is_draft: bool | None
    pipeline_stage: str | None
    ci_status: str | None
    updated_at: datetime | None


class ContributorRow(BaseModel):
    author: str
    pr_count: int
    merged_count: int
    open_count: int


class IssueRow(BaseModel):
    number: int
    title: str
    author: PublicLogin
    state: Literal["open", "closed"]
    comments: int
    updated_at: datetime | None


@router.get("/pull-requests", response_model=list[PullRequestRow])
async def pull_requests(db: DbSession, _: CurrentUser):
    stmt = (
        select(
            *_PR_FIELDS, PullRequest.state, PullRequest.is_draft,
            PullRequest.pipeline_stage, PullRequest.ci_status, PullRequest.updated_at,
        )
        .where(*_PUBLIC_PRS)
        .order_by(PullRequest.updated_at.desc(), PullRequest.pr_number.desc())
        .limit(200)
    )
    return [PullRequestRow.model_validate(row) for row in (await db.execute(stmt)).mappings()]


@router.get("/contributors", response_model=list[ContributorRow])
async def contributors(db: DbSession, _: CurrentUser):
    # Preserve the bounded snapshot for clients using the previous endpoint.
    return await _contributor_activity(db, limit=100)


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


_issue_lock = asyncio.Lock()
_issue_cache: tuple[float, list[IssueRow] | None] | None = None
_ISSUE_LIMIT = 100
_RETRY_SECONDS = 60


async def _fetch_issues() -> list[IssueRow]:
    # An explicit empty candidate disables credential lookup, including global settings.
    async with GitHubAsyncClient(
        audit_source="community_project", credential=global_github_credential(candidate=""),
        trust_env=False, follow_redirects=False, timeout=8,
    ) as client:
        response = await client.get("/search/issues", params={
            "q": f"repo:{_PUBLIC_REPO} is:issue", "sort": "updated", "order": "desc", "per_page": _ISSUE_LIMIT,
        })
        response.raise_for_status()
        data = response.json()
    if not isinstance(data, dict) or data.get("incomplete_results") or not isinstance(data.get("items"), list):
        raise ValueError("Invalid GitHub search response")
    rows = []
    for item in data["items"][:_ISSUE_LIMIT]:
        if not isinstance(item, dict) or "pull_request" in item:
            continue
        number = item.get("number")
        if (
            type(number) is not int or number <= 0
            or item.get("repository_url") != f"{GITHUB_API_URL}/repos/{_PUBLIC_REPO}"
            or item.get("html_url") != f"https://github.com/{_PUBLIC_REPO}/issues/{number}"
        ):
            continue
        user = item.get("user")
        rows.append(IssueRow(
            number=number, title=item.get("title"), author=user.get("login") if isinstance(user, dict) else None,
            state=item.get("state"), comments=item.get("comments"), updated_at=item.get("updated_at"),
        ))
    return rows


@router.get("/issues", response_model=list[IssueRow])
async def issues(_: CurrentUser) -> list[IssueRow]:
    """Coalesce concurrent requests and also back off on upstream failures."""
    global _issue_cache
    async with _issue_lock:
        if _issue_cache is None or time.monotonic() >= _issue_cache[0]:
            try:
                rows = await _fetch_issues()
            except (httpx.HTTPError, ValueError):
                _issue_cache = (time.monotonic() + _RETRY_SECONDS, None)
            else:
                _issue_cache = (time.monotonic() + 300, rows)
        if _issue_cache[1] is None:
            raise HTTPException(
                status_code=503, detail="公开 Issue 暂时不可用，请稍后重试",
                headers={"Retry-After": str(_RETRY_SECONDS)},
            )
        return _issue_cache[1]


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
