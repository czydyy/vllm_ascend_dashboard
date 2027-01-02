from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query

from api.deps import CurrentUser, DbSession
from contracts.schemas.pr_pipeline import (
    PRActivity,
    PRDateBasis,
    PRPipelineContributorsResponse,
    PRPipelineListResponse,
    PRPipelineMetrics,
    PRWorkQueue,
    PRWorkReason,
    PRWorkSortBy,
    PullRequestResponse,
)
from infrastructure.core.config import settings
from pr_pipeline.pr_pipeline_service import PRPipelineService
from pr_pipeline.work_queue import get_work_queue

router = APIRouter()

service = PRPipelineService()


def _target_repo() -> tuple[str, str]:
    """Read repository coordinates dynamically so runtime GitHub config updates take effect."""
    return settings.GITHUB_OWNER, settings.GITHUB_REPO


def _pipeline(
    base_branch: Annotated[list[str] | None, Query(description="PR 目标分支，可重复传入")] = None,
    start_date: date | None = None,
    end_date: date | None = None,
    all_time: bool = False,
) -> PRPipelineService:
    if (start_date is None) != (end_date is None):
        raise HTTPException(422, "请同时提供起止日期")
    if start_date and end_date:
        if all_time or not date(1970, 1, 1) <= start_date <= end_date <= date(2100, 12, 31):
            raise HTTPException(422, "日期范围无效")
    return PRPipelineService(base_branch, start_date=start_date, end_date=end_date, all_time=all_time)


ScopedPipeline = Annotated[PRPipelineService, Depends(_pipeline)]


@router.get("/branches", response_model=list[str])
async def get_branches(db: DbSession, current_user: CurrentUser):
    owner, repo = _target_repo()
    return await service.get_branches(db, owner, repo)


@router.get("/activity", response_model=PRActivity)
async def activity(db: DbSession, current_user: CurrentUser, pipeline: ScopedPipeline):
    owner, repo = _target_repo()
    return await pipeline.get_activity(db, owner, repo)


@router.get("/work-queue", response_model=PRWorkQueue)
async def work_queue(
    db: DbSession,
    current_user: CurrentUser,
    base_branch: Annotated[list[str] | None, Query(description="PR 目标分支，可重复传入")] = None,
    reason: PRWorkReason | None = None,
    sort_by: PRWorkSortBy = Query(default="updated_desc"),
    search: str | None = Query(default=None, max_length=200),
    active_days: int | None = Query(default=None, ge=1, le=3650),
    exclude_conflicts: bool = Query(default=False),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    owner, repo = _target_repo()
    return await get_work_queue(
        db,
        owner,
        repo,
        base_branch,
        reason,
        page,
        page_size,
        sort_by=sort_by,
        search=search,
        active_days=active_days,
        exclude_conflicts=exclude_conflicts,
        allow_author_search=True,
    )


@router.get("/list", response_model=PRPipelineListResponse)
async def get_list(
    db: DbSession,
    current_user: CurrentUser,
    pipeline: ScopedPipeline,
    state: str | None = Query(default=None),
    author: str | None = Query(default=None),
    pipeline_stage: str | None = Query(default=None),
    review_status: str | None = Query(default=None),
    ci_status: str | None = Query(default=None),
    is_draft: bool | None = Query(default=None),
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    date_basis: PRDateBasis = Query(default="created"),
    label: str | None = Query(default=None),
    search: str | None = Query(default=None),
    sort_by: str = Query(default="updated_at"),
    sort_order: str = Query(default="desc"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    owner, repo = _target_repo()
    return await pipeline.get_list(
        db, owner, repo,
        state=state, author=author, pipeline_stage=pipeline_stage,
        review_status=review_status, ci_status=ci_status,
        is_draft=is_draft,
        date_from=date_from, date_to=date_to, date_basis=date_basis,
        label=label, search=search,
        sort_by=sort_by, sort_order=sort_order,
        page=page, page_size=page_size,
    )


@router.get("/metrics", response_model=PRPipelineMetrics)
async def get_metrics(
    db: DbSession,
    current_user: CurrentUser,
    pipeline: ScopedPipeline,
    days: int = Query(default=30, ge=1, le=365),
):
    owner, repo = _target_repo()
    return await pipeline.get_metrics(db, owner, repo, days)


@router.get(
    "/contributors", response_model=PRPipelineContributorsResponse,
    response_model_exclude={"items": {"__all__": {"emails", "primary_email"}}},
)
async def get_contributors(
    db: DbSession,
    current_user: CurrentUser,
    pipeline: ScopedPipeline,
    days: int = Query(default=30, ge=1, le=365),
    type: str | None = Query(default=None),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
    company: str | None = Query(default=None),
    sort_by: str = Query(default="pr_count"),
):
    owner, repo = _target_repo()
    return await pipeline.get_contributors(
        db, owner, repo, days, type, skip, limit, company, sort_by, include_emails=False,
    )


@router.get("/{pr_number}", response_model=PullRequestResponse)
async def get_pr_detail(
    db: DbSession,
    current_user: CurrentUser,
    pr_number: int,
):
    owner, repo = _target_repo()
    result = await service.get_pr_detail(db, owner, repo, pr_number)
    if not result:
        raise HTTPException(status_code=404, detail=f"PR #{pr_number} not found")
    return result
