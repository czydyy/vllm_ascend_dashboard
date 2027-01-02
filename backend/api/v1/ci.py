"""
CI 数据 API 路由
Phase 2: 实现数据采集和展示
"""
import json
import logging
import re
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any, Literal

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from pydantic import BaseModel, Field
from sqlalchemy import (
    Select,
    String,
    case,
    cast,
    delete,
    func,
    or_,
    select,
    text,
    tuple_,
    update,
)
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import CurrentAdminUser, CurrentSuperAdminUser, CurrentUser, DbSession
from contracts.schemas import (
    CIResultResponse,
    CIRunJobStats,
    CISyncResponse,
    DailyFailureBatchUpdateRequest,
    DailyFailureDeletedPageResponse,
    DailyFailureFilterOptions,
    DailyFailureJob,
    DailyFailureListResponse,
    DailyFailurePageResponse,
    DailyFailureProblemCategoriesResponse,
    DailyFailureProblemCategoriesUpdateRequest,
    DailyFailureRestoreRequest,
    DailyFailureStats,
    DailyFailureUpdateRequest,
    FailureAnalysisListResponse,
    FailureAnalysisResponse,
    NightlyConfigModelFoUpdateRequest,
    NightlyConfigPlUpdateRequest,
    NightlyGanttResponse,
    WorkflowBranchArchiveCreateRequest,
    WorkflowBranchArchiveItem,
    WorkflowBranchArchiveListResponse,
    WorkflowBranchArchiveRecord,
    WorkflowBranchCard,
    WorkflowBranchWorkflowSummary,
    WorkflowCaseStats,
    WorkflowLatestResult,
    WorkflowLatestRun,
    WorkflowStatusBranchCardsResponse,
    WorkflowStatusDeletedPageResponse,
    WorkflowStatusDeleteRequest,
    WorkflowStatusPageResponse,
    WorkflowStatusRestoreRequest,
    WorkflowStatusRun,
    WorkflowStatusSummary,
)
from iam.guard import require
from iam.shares import ShareOptions, issue_share, resolve_share, revoke_shares
from infrastructure.core.config import settings
from infrastructure.core.github_credentials import global_github_configured
from infrastructure.persistence.models import (
    CIBranchCardArchive,
    CIJob,
    CIResult,
    DailyFailureRecord,
    NightlyTestCase,
    WorkflowConfig,
)
from infrastructure.persistence.run_attempts import (
    extract_run_attempt,
    resolve_effective_jobs_by_run,
    resolve_effective_run_jobs,
)
from services.ci_run_sync import (
    extract_renamed_branch,
    match_watch_rules_for_run,
    refresh_active_runs_from_github,
    refresh_single_run_from_github,
    rule_could_match_without_inputs,
)
from services.ci_workflow_watch import (
    WorkflowWatchConfigSchema,
    fetch_workflow_yaml_inputs,
    get_watch_config,
    is_workflow_file_pattern,
    load_or_fetch_run_inputs,
    normalize_hyphen_release_branch,
    resolve_branch_alias_for_matched_rules,
    resolve_tracking_for_matched_rules,
    rule_matches_workflow,
    rules_need_inputs,
    save_watch_config,
)
from services.problem_categories import (
    DAILY_FAILURE_PROBLEM_CATEGORIES_CONFIG_KEY as DAILY_FAILURE_PROBLEM_CATEGORIES_CONFIG_KEY,
)
from services.problem_categories import (
    DEFAULT_DAILY_FAILURE_PROBLEM_CATEGORIES as DEFAULT_DAILY_FAILURE_PROBLEM_CATEGORIES,
)
from services.problem_categories import (
    load_daily_failure_problem_categories as _load_daily_failure_problem_categories,
)
from services.problem_categories import (
    normalize_problem_categories_str as _normalize_problem_categories_str,
)
from services.problem_categories import (
    save_daily_failure_problem_categories,
)

logger = logging.getLogger(__name__)

router = APIRouter()


def _json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except (TypeError, ValueError):
            return {}
    return {}

@router.get("/workflows/latest", response_model=list[WorkflowLatestResult])
async def get_workflows_latest_results(
    db: DbSession,
    _: CurrentUser,
    workflow_name: str | None = None,
    hardware: str | None = None,
):
    """运营总览：按配置顺序取每个启用工作流的最新运行，保留未采集的配置。"""
    return await _latest_workflow_results(
        db, run_ids=select(CIResult.id).where(CIResult.deleted_at.is_(None)), run_url=_github_run_url,
        workflow_name=workflow_name, hardware=hardware,
    )


async def _latest_workflow_results(
    db: AsyncSession,
    *,
    run_ids: Select,
    run_url: Callable[[int], str | None],
    workflow_name: str | None = None,
    hardware: str | None = None,
):
    # 按运行时间而非完成时间排序，避免上一轮已完成的运行盖过正在执行的运行。
    latest_id = (
        run_ids
        .where(CIResult.workflow_name == WorkflowConfig.workflow_name)
        .order_by(func.coalesce(CIResult.started_at, CIResult.created_at).desc(), CIResult.run_id.desc())
        .limit(1)
        .correlate(WorkflowConfig)
        .scalar_subquery()
    )
    stmt = (
        select(
            WorkflowConfig.workflow_name, WorkflowConfig.hardware,
            CIResult.run_id, CIResult.status, CIResult.conclusion,
            CIResult.started_at, CIResult.duration_seconds,
        )
        .select_from(WorkflowConfig)
        .outerjoin(CIResult, CIResult.id == latest_id)
        .where(WorkflowConfig.enabled)
        .order_by(WorkflowConfig.display_order, WorkflowConfig.id)
    )
    if workflow_name:
        stmt = stmt.where(WorkflowConfig.workflow_name == workflow_name)
    if hardware:
        stmt = stmt.where(WorkflowConfig.hardware == hardware)

    return [
        WorkflowLatestResult(
            workflow_name=row.workflow_name,
            hardware=row.hardware,
            latest_run=WorkflowLatestRun(
                run_id=row.run_id,
                status=row.status,
                conclusion=row.conclusion,
                started_at=row.started_at,
                duration_seconds=row.duration_seconds,
                github_html_url=run_url(row.run_id),
            ) if row.run_id is not None else None,
        )
        for row in (await db.execute(stmt)).all()
    ]


@router.get("/runs", response_model=list[CIResultResponse])
async def list_runs(
    db: DbSession,
    workflow_name: str | None = None,
    status: str | None = None,
    hardware: str | None = None,
    start_time: datetime | None = None,
    end_time: datetime | None = None,
    limit: int = Query(100, ge=1, le=5000)
):
    """获取 CI 运行列表（只返回启用的 workflow 的运行记录）"""
    # 获取启用的 workflow 配置（含时间窗口）
    enabled_stmt = select(
        WorkflowConfig.workflow_name,
        WorkflowConfig.stats_start_hour,
        WorkflowConfig.stats_end_hour,
    ).where(WorkflowConfig.enabled)
    enabled_result = await db.execute(enabled_stmt)
    wf_configs = [(row[0], row[1], row[2]) for row in enabled_result.all()]
    enabled_workflows = [wc[0] for wc in wf_configs]

    # 如果没有启用的 workflow，直接返回空列表
    if not enabled_workflows:
        return []

    # 看板展示启用的 Workflow 的全部已采集运行；统计时间窗口只用于
    # 过滤 push/pull_request 等非 Nightly 运行（在采集阶段完成），
    # 不再在查询阶段隐藏 schedule / workflow_dispatch 运行。
    stmt = select(CIResult).where(
        CIResult.workflow_name.in_(enabled_workflows),
        CIResult.deleted_at.is_(None),
    )

    if workflow_name:
        stmt = stmt.where(CIResult.workflow_name == workflow_name)
    if status:
        stmt = stmt.where(CIResult.status == status)
    if hardware:
        stmt = stmt.where(CIResult.hardware == hardware)

    # Workflow 列表统一按开始时间筛选和排序。
    run_belonging_time = CIResult.started_at
    if start_time:
        stmt = stmt.where(run_belonging_time >= start_time)
    if end_time:
        stmt = stmt.where(run_belonging_time <= end_time)
    stmt = stmt.order_by(run_belonging_time.desc()).limit(limit)

    result = await db.execute(stmt)
    runs = list(result.scalars().all())
    if not runs:
        return []

    run_ids = [run.run_id for run in runs]
    # 与 /runs/{run_id}/jobs 详情保持同一口径：首轮为基准，后续重跑成功覆盖失败，同 Run 取消后重跑失败升级为失败。
    job_rows = (await db.execute(
        select(
            CIJob.run_id,
            CIJob.job_id,
            CIJob.job_name,
            CIJob.status,
            CIJob.conclusion,
            CIJob.started_at,
            CIJob.completed_at,
            CIJob.data,
        ).where(CIJob.run_id.in_(run_ids))
    )).all()
    attempt_by_run = {run.run_id: extract_run_attempt(run.data) for run in runs}
    run_status_by_id = {run.run_id: run.status for run in runs}
    effective_rows = resolve_effective_jobs_by_run(
        job_rows,
        attempt_by_run=attempt_by_run,
        run_status_by_id=run_status_by_id,
    )
    counters: dict[int, dict[str, int]] = {}
    for row in effective_rows:
        c = counters.setdefault(
            row.run_id,
            {"total": 0, "executed": 0, "skipped": 0, "success": 0,
             "failure": 0, "in_progress": 0, "cancelled": 0},
        )
        c["total"] += 1
        conclusion = row.conclusion
        if conclusion is not None and conclusion != "skipped":
            c["executed"] += 1
        if conclusion == "skipped":
            c["skipped"] += 1
        elif conclusion == "success":
            c["success"] += 1
        elif conclusion == "failure":
            c["failure"] += 1
        elif conclusion == "cancelled":
            c["cancelled"] += 1
        if row.status == "in_progress":
            c["in_progress"] += 1
    job_stats_by_run = {
        run_id: CIRunJobStats(**vals) for run_id, vals in counters.items()
    }

    def _to_run_response(run: CIResult) -> CIResultResponse:
        response = CIResultResponse.model_validate(run)
        response.job_stats = job_stats_by_run.get(run.run_id)
        return response

    return [_to_run_response(run) for run in runs]


_WORKFLOW_INFRA_JOB_KEYWORDS = (
    "build",
    "parse",
    "setup",
    "merge",
    "export",
    "generate",
    "remove",
    "clear",
)


def _workflow_run_payload(run: CIResult) -> dict[str, Any]:
    return _json_object(run.data)


def _workflow_run_created_at(run: CIResult) -> datetime | None:
    payload = _workflow_run_payload(run)
    raw_created = payload.get("created_at") or payload.get("run_started_at")
    if isinstance(raw_created, str) and raw_created:
        try:
            return datetime.fromisoformat(raw_created.replace("Z", "+00:00"))
        except ValueError:
            pass
    return run.started_at or run.created_at


def _workflow_run_display_name(run: CIResult) -> str:
    payload = _workflow_run_payload(run)
    name = payload.get("name")
    return str(name) if name else run.workflow_name


def _workflow_run_pr_number(run: CIResult, display_name: str) -> int | None:
    payload = _workflow_run_payload(run)
    pull_requests = payload.get("pull_requests")
    if isinstance(pull_requests, list):
        for item in pull_requests:
            if isinstance(item, dict) and item.get("number"):
                try:
                    return int(item["number"])
                except (TypeError, ValueError):
                    continue
    match = re.search(r"\(PR\)\s*#?(\d+)", display_name, flags=re.IGNORECASE)
    if match:
        return int(match.group(1))
    return None


def _workflow_run_category(run: CIResult, display_name: str) -> str:
    lowered = display_name.lower()
    if "(pr)" in lowered or run.event == "pull_request":
        return "PR"
    if "(daily)" in lowered or "schedule daily" in lowered:
        return "Daily"
    if display_name.startswith("Image") or "image build" in lowered:
        return "Image"
    if display_name.startswith("Nightly-"):
        return "scheduled"
    if display_name.startswith("Weekly"):
        return "Weekly"
    if "build" in lowered:
        return "Image"
    return "Other"


def _workflow_case_stats(jobs: list[Any]) -> WorkflowCaseStats | None:
    test_jobs = [
        job for job in jobs
        if not any(keyword in str(job.job_name or "").lower() for keyword in _WORKFLOW_INFRA_JOB_KEYWORDS)
    ]
    if not test_jobs:
        return None

    success = 0
    failure = 0
    in_progress = 0
    skipped = 0
    for job in test_jobs:
        conclusion = job.conclusion
        if conclusion == "success":
            success += 1
        elif conclusion in {"skipped", "neutral"}:
            skipped += 1
        elif job.status != "completed":
            in_progress += 1
        else:
            failure += 1

    return WorkflowCaseStats(
        total=len(test_jobs),
        success=success,
        failure=failure,
        in_progress=in_progress,
        skipped=skipped,
    )


def _github_run_url(run_id: int) -> str | None:
    if not settings.GITHUB_OWNER or not settings.GITHUB_REPO:
        return None
    return f"https://github.com/{settings.GITHUB_OWNER}/{settings.GITHUB_REPO}/actions/runs/{run_id}"


def _github_pr_url(pr_number: int | None) -> str | None:
    if pr_number is None or not settings.GITHUB_OWNER or not settings.GITHUB_REPO:
        return None
    return f"https://github.com/{settings.GITHUB_OWNER}/{settings.GITHUB_REPO}/pull/{pr_number}"


def _build_workflow_status_run(
    run: CIResult,
    *,
    display_name: str,
    cases: WorkflowCaseStats | None,
    branch: str | None = None,
    tracked: bool = False,
) -> WorkflowStatusRun:
    category = _workflow_run_category(run, display_name)
    pr_number = _workflow_run_pr_number(run, display_name)
    resolved_branch = (
        (branch or "").strip()
        or extract_renamed_branch(run.data)
        or _normalize_daily_failure_branch(run.branch)
        or None
    )
    return WorkflowStatusRun(
        run_id=run.run_id,
        workflow_name=run.workflow_name,
        display_name=display_name,
        category=category,
        branch=resolved_branch,
        pr_number=pr_number,
        pr_url=_github_pr_url(pr_number),
        status=run.status,
        conclusion=run.conclusion,
        hardware=run.hardware,
        duration_seconds=run.duration_seconds,
        tracked=tracked,
        created_at=_workflow_run_created_at(run),
        html_url=_github_run_url(run.run_id),
        cases=cases,
        deleted_at=getattr(run, "deleted_at", None),
        deleted_by=getattr(run, "deleted_by", None),
    )


@router.get("/workflow-watch-config", response_model=WorkflowWatchConfigSchema)
async def get_workflow_watch_config(
    db: DbSession,
    _: CurrentUser,
    section: str | None = Query(None),
):
    """获取 CI Workflow Status 关注规则配置。"""
    _ = section
    return await get_watch_config(db)


def _require_watch_rule_changes(
    request: Request,
    previous: WorkflowWatchConfigSchema,
    payload: WorkflowWatchConfigSchema,
) -> None:
    """配置和规则共用 PUT；只对实际发生的规则变更追加鉴权。"""
    # 保存时会去掉 ID 首尾空白，并为缺失值生成 ID，不能据此混淆增删操作。
    new_ids = {rule.id.strip() for rule in payload.rules}
    if "" in new_ids or len(new_ids) != len(payload.rules):
        raise HTTPException(422, "Workflow 规则 ID 不能为空或重复")

    retained = [rule for rule in previous.rules if rule.id in new_ids]
    if len({rule.id for rule in retained}) < len(previous.rules):
        require(request, "ci.config.delete")
    # 保留顺序比较，纯删除无需编辑权限；更改过滤开关会影响所有规则。
    if retained != payload.rules or previous.filterEnabled != payload.filterEnabled:
        require(request, "ci.config.edit")


@router.put("/workflow-watch-config", response_model=WorkflowWatchConfigSchema)
async def update_workflow_watch_config(
    payload: WorkflowWatchConfigSchema,
    db: DbSession,
    current_user: CurrentUser,
    request: Request,
    confirm_history_from: int | None = Query(None, ge=0, le=90),
):
    """保存 CI Workflow Status 关注规则配置。"""
    from services.ci_agent_config import get_ci_auto_analysis_state

    previous = await get_watch_config(db)
    _require_watch_rule_changes(request, previous, payload)
    if payload.syncDaysBack > previous.syncDaysBack and (await get_ci_auto_analysis_state(db))[0]:
        require(request, "ci.config.auto_analysis")
        if confirm_history_from != previous.syncDaysBack:
            raise HTTPException(409, {
                "code": "confirm_history_analysis",
                "before": previous.syncDaysBack,
                "after": payload.syncDaysBack,
            })
    return await save_watch_config(db, payload, updated_by=current_user.username)


@router.get("/workflow-watch-config/workflow-inputs")
async def get_workflow_yaml_inputs(
    db: DbSession,
    _: CurrentUser,
    request: Request,
    workflow_file: str = Query(..., min_length=1),
    repository: str | None = Query(None),
    branch: str = Query("main"),
):
    """从 GitHub 同步指定代码仓/分支下 Workflow YAML 中定义的 inputs 参数列表。"""
    require(request, "ci.config.watch")
    cfg = await get_watch_config(db)
    target_repo = (repository or cfg.defaultRepository or "").strip()
    if not target_repo:
        raise HTTPException(422, "请指定 Workflow 代码仓")
    try:
        workflow_name, inputs = await fetch_workflow_yaml_inputs(
            db, target_repo, workflow_file, branch
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"读取 Workflow YAML 失败: {exc}",
        ) from exc
    return {
        "repository": target_repo,
        "workflowFile": workflow_file,
        "branch": branch,
        "workflowName": workflow_name,
        "inputs": [item.model_dump() for item in inputs],
    }


def _unquote_json_scalar(value: Any) -> str | None:
    """Normalize MySQL JSON_EXTRACT quoted scalars and SQLite raw scalars."""
    if value is None:
        return None
    if isinstance(value, str):
        text_val = value.strip()
        if not text_val or text_val == "null":
            return None
        if len(text_val) >= 2 and text_val[0] == '"' and text_val[-1] == '"':
            try:
                parsed = json.loads(text_val)
                return str(parsed) if parsed is not None else None
            except Exception:  # noqa: BLE001
                return text_val[1:-1]
        return text_val
    return str(value)


def _workflow_status_state(item: WorkflowStatusRun) -> str:
    if item.conclusion == "success":
        return "success"
    if item.conclusion in ("skipped", "neutral"):
        return "skipped"
    if item.status not in ("completed", "success"):
        return "running"
    return "failure"


def _branch_name_sort_key(branch_name: str) -> tuple[int, tuple[int, ...], str]:
    """Order branch names: main -> main* custom -> releases/v* desc -> others asc."""
    name = (branch_name or "").strip()
    low = name.lower()
    if low == "main":
        return (0, (), low)
    if low.startswith("main"):
        return (1, (), low)
    ver_match = re.match(r"^releases/v(\d+(?:\.\d+)*)", low)
    if ver_match:
        nums = tuple(-int(p) for p in ver_match.group(1).split("."))
        return (2, nums, low)
    if low.startswith("releases/"):
        return (3, (), low)
    return (4, (), low)


def _parse_branch_filters(branch: str | None) -> list[str]:
    if branch is None:
        return []
    branch_filters: list[str] = []
    seen_branches: set[str] = set()
    for raw_br in branch.split(","):
        cleaned_br = raw_br.strip()
        if not cleaned_br:
            continue
        lowered_br = cleaned_br.lower()
        if lowered_br == "all":
            return []
        if lowered_br not in seen_branches:
            seen_branches.add(lowered_br)
            branch_filters.append(lowered_br)
    return branch_filters


def _branch_matches_filters(branch_name: str, branch_filters: list[str]) -> bool:
    if not branch_filters:
        return True
    eff_lower = (branch_name or "").strip().lower()
    return any(
        eff_lower.startswith("releases") if target == "releases" else eff_lower == target
        for target in branch_filters
    )


@router.get("/workflow-status", response_model=WorkflowStatusPageResponse)
async def list_workflow_status_runs(
    db: DbSession,
    _: CurrentUser,
    start_time: datetime | None = None,
    end_time: datetime | None = None,
    categories: str | None = None,
    hardware: str | None = None,
    branch: str | None = None,
    tracked_only: bool = False,
    include_cases: bool = True,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=5000),
):
    return await _workflow_status_page(
        db, start_time, end_time, categories, hardware, branch, tracked_only, include_cases, page, page_size,
    )


async def _workflow_status_page(
    db: AsyncSession, start_time: datetime | None, end_time: datetime | None,
    categories: str | None, hardware: str | None, branch: str | None,
    tracked_only: bool, include_cases: bool, page: int, page_size: int,
    *, scope: tuple[Any, ...] = (),
):
    """Workflow Status 分页列表：仅查询 CI 运行自身采集的 CIResult，服务端分页与统计，仅按当前页加载 Job 用例明细。"""
    selected_categories: set[str] | None = None
    if categories is not None:
        parsed_categories = {c.strip() for c in categories.split(",") if c.strip()}
        selected_categories = parsed_categories or None
    branch_filters = _parse_branch_filters(branch)
    hardware_filter = (hardware or "").strip() or None

    watch_config = await get_watch_config(db)
    active_rules = [r for r in watch_config.rules if r.enabled]
    apply_watch_filter = bool(watch_config.filterEnabled and active_rules)
    need_input_rules = rules_need_inputs(active_rules) if (apply_watch_filter or tracked_only) else False

    belonging_time = func.coalesce(CIResult.started_at, CIResult.created_at)
    base_conditions: list[Any] = [CIResult.deleted_at.is_(None), *scope]
    if start_time:
        base_conditions.append(belonging_time >= start_time)
    if end_time:
        base_conditions.append(belonging_time <= end_time)
    if hardware_filter:
        base_conditions.append(CIResult.hardware == hardware_filter)

    ci_runs_by_id: dict[int, CIResult] = {}
    available_branches: list[str] = []
    success_count = 0
    failure_count = 0
    running_count = 0

    if not apply_watch_filter and selected_categories is None and not tracked_only and not branch_filters:
        # 真正的数据库侧聚合 + LIMIT/OFFSET 分页，避免把全表 CIResult.data 拉进内存
        summary_stmt = select(CIResult.status, CIResult.conclusion, func.count(CIResult.id))
        if base_conditions:
            summary_stmt = summary_stmt.where(*base_conditions)
        summary_stmt = summary_stmt.group_by(CIResult.status, CIResult.conclusion)
        summary_rows = (await db.execute(summary_stmt)).all()
        total = 0
        for row_status, row_conclusion, cnt in summary_rows:
            c = int(cnt or 0)
            total += c
            if row_conclusion == "success":
                success_count += c
            elif row_conclusion in ("skipped", "neutral"):
                continue
            elif row_status not in ("completed", "success"):
                running_count += c
            else:
                failure_count += c

        renamed_expr = case(
            (
                func.json_valid(CIResult.data),
                func.json_extract(CIResult.data, "$.dashboard_evidence.renamed_branch"),
            ),
            else_=None,
        )
        branch_stmt = select(CIResult.branch, renamed_expr).distinct()
        if base_conditions:
            branch_stmt = branch_stmt.where(*base_conditions)
        branch_rows = (await db.execute(branch_stmt)).all()
        available_branch_map: dict[str, str] = {}
        for raw_branch, raw_renamed in branch_rows:
            renamed = _unquote_json_scalar(raw_renamed)
            eff_branch = (
                normalize_hyphen_release_branch(renamed)
                if renamed
                else (_normalize_daily_failure_branch(raw_branch) or "")
            ).strip()
            if eff_branch:
                low = eff_branch.lower()
                if low not in available_branch_map:
                    available_branch_map[low] = eff_branch
        available_branches = sorted(available_branch_map.values(), key=_branch_name_sort_key)

        offset = (page - 1) * page_size
        page_stmt = select(CIResult)
        if base_conditions:
            page_stmt = page_stmt.where(*base_conditions)
        page_stmt = (
            page_stmt.order_by(belonging_time.desc(), CIResult.id.desc())
            .offset(offset)
            .limit(page_size)
        )
        page_ci_runs = list((await db.execute(page_stmt)).scalars().all())
        ci_runs_by_id = {run.run_id: run for run in page_ci_runs}
        page_items = [
            _build_workflow_status_run(
                run,
                display_name=_workflow_run_display_name(run),
                cases=None,
            )
            for run in page_ci_runs
        ]
    else:
        # 筛选模式（规则/分类筛选）：单次读取 CIResult.data 并在 Python 中解析一次，
        # 避免 MySQL 对同一行重复执行多次 JSON_VALID + JSON_EXTRACT。
        light_stmt = select(
            CIResult.id,
            CIResult.run_id,
            CIResult.workflow_name,
            CIResult.status,
            CIResult.conclusion,
            CIResult.event,
            CIResult.branch,
            CIResult.started_at,
            CIResult.created_at,
            CIResult.data,
        )
        if base_conditions:
            light_stmt = light_stmt.where(*base_conditions)
        light_stmt = light_stmt.order_by(belonging_time.desc(), CIResult.id.desc())
        light_rows = (await db.execute(light_stmt)).all()

        candidates: list[dict[str, Any]] = []
        run_meta: dict[int, dict[str, Any]] = {}
        for row in light_rows:
            payload = _json_object(row.data)
            raw_name = payload.get("name")
            display_name = str(raw_name).strip() if raw_name else row.workflow_name
            lowered = display_name.lower()
            if "(pr)" in lowered or row.event == "pull_request":
                category = "PR"
            elif "(daily)" in lowered or "schedule daily" in lowered:
                category = "Daily"
            elif display_name.startswith("Image") or "image build" in lowered:
                category = "Image"
            elif display_name.startswith("Nightly-"):
                category = "scheduled"
            elif display_name.startswith("Weekly"):
                category = "Weekly"
            elif "build" in lowered:
                category = "Image"
            else:
                category = "Other"

            if selected_categories is not None and category not in selected_categories:
                continue

            raw_path = payload.get("path")
            wf_path = str(raw_path).strip() if raw_path else None
            raw_branch = payload.get("head_branch")
            head_branch = str(raw_branch).strip() if raw_branch else row.branch
            raw_event = payload.get("event")
            ev = str(raw_event).strip() if raw_event else row.event
            candidates.append(
                {
                    "run_id": row.run_id,
                    "workflow_name": row.workflow_name,
                    "display_name": display_name,
                    "status": row.status,
                    "conclusion": row.conclusion,
                    "created_at": row.started_at or row.created_at,
                }
            )
            run_meta[row.run_id] = {
                "workflow_name": row.workflow_name,
                "display_name": display_name,
                "workflow_path": wf_path,
                "head_branch": head_branch,
                "renamed_branch": extract_renamed_branch(row.data),
                "event": ev,
                "sample_job_id": None,
            }

        resolved_branch_by_run: dict[int, str] = {}
        tracked_by_run: dict[int, bool] = {}
        if apply_watch_filter or tracked_only:
            candidate_meta = {
                rid: meta for rid, meta in run_meta.items()
                if not active_rules
                or any(
                    rule_matches_workflow(
                        rule,
                        workflow_name=meta["workflow_name"],
                        display_name=meta["display_name"],
                        workflow_path=meta.get("workflow_path"),
                    )
                    for rule in active_rules
                )
            }
            if need_input_rules and candidate_meta:
                # GET 接口只读本地 DB inputs 缓存，不在页面查询时同步拉取 GitHub 日志。
                inputs_cache = await load_or_fetch_run_inputs(
                    db,
                    watch_config.defaultRepository or "",
                    candidate_meta,
                    fetch_missing=False,
                )
            else:
                inputs_cache = {}
            matched_candidates: list[dict[str, Any]] = []
            for entry in candidates:
                rid = entry["run_id"]
                meta = run_meta.get(rid, {})
                cached = inputs_cache.get(rid)
                wf_path_val = meta.get("workflow_path") or (cached.workflow_path if cached else None)
                head_branch_val = meta.get("head_branch") or (cached.head_branch if cached else None)
                event_val = meta.get("event") or (cached.event if cached else None)
                inputs_val = (
                    cached.inputs_json
                    if (cached and isinstance(cached.inputs_json, dict) and cached.inputs_json)
                    else None
                )
                matched_rules = match_watch_rules_for_run(
                    watch_config,
                    workflow_name=meta.get("workflow_name", entry["workflow_name"]),
                    display_name=meta.get("display_name", entry["display_name"]),
                    workflow_path=wf_path_val,
                    head_branch=head_branch_val,
                    event=event_val,
                    inputs=inputs_val,
                )
                if apply_watch_filter and not matched_rules:
                    continue
                if matched_rules:
                    alias = resolve_branch_alias_for_matched_rules(
                        matched_rules,
                        head_branch=head_branch_val,
                        event=event_val,
                        inputs=inputs_val,
                        run_name=meta.get("display_name", entry["display_name"]),
                    )
                    if alias:
                        resolved_branch_by_run[rid] = alias
                if active_rules:
                    is_tracked, tracked_alias = resolve_tracking_for_matched_rules(
                        matched_rules,
                        head_branch=head_branch_val,
                        event=event_val,
                        inputs=inputs_val,
                    )
                    if tracked_alias:
                        resolved_branch_by_run[rid] = tracked_alias
                else:
                    is_tracked = True
                if tracked_only and not is_tracked:
                    continue
                tracked_by_run[rid] = is_tracked
                matched_candidates.append(entry)
        else:
            matched_candidates = candidates

        available_branch_map: dict[str, str] = {}
        eff_branch_by_run: dict[int, str] = {}
        for entry in matched_candidates:
            rid = entry["run_id"]
            meta = run_meta.get(rid, {})
            eff_branch = (
                resolved_branch_by_run.get(rid)
                or meta.get("renamed_branch")
                or _normalize_daily_failure_branch(meta.get("head_branch"))
                or ""
            ).strip()
            eff_branch_by_run[rid] = eff_branch
            if eff_branch:
                low = eff_branch.lower()
                if low not in available_branch_map:
                    available_branch_map[low] = eff_branch
        available_branches = sorted(available_branch_map.values(), key=_branch_name_sort_key)

        if branch_filters:
            matched_candidates = [
                entry
                for entry in matched_candidates
                if _branch_matches_filters(
                    eff_branch_by_run.get(entry["run_id"], ""),
                    branch_filters,
                )
            ]

        for entry in matched_candidates:
            concl = entry["conclusion"]
            st = entry["status"]
            if concl == "success":
                success_count += 1
            elif concl in ("skipped", "neutral"):
                continue
            elif st not in ("completed", "success"):
                running_count += 1
            else:
                failure_count += 1

        total = len(matched_candidates)
        offset = (page - 1) * page_size
        page_run_ids = [entry["run_id"] for entry in matched_candidates[offset : offset + page_size]]
        page_items = []
        if page_run_ids:
            fetched_runs = list(
                (await db.execute(select(CIResult).where(CIResult.run_id.in_(page_run_ids), *scope)))
                .scalars()
                .all()
            )
            ci_runs_by_id = {run.run_id: run for run in fetched_runs}
            for rid in page_run_ids:
                run = ci_runs_by_id.get(rid)
                if run is None:
                    continue
                page_items.append(
                    _build_workflow_status_run(
                        run,
                        display_name=_workflow_run_display_name(run),
                        cases=None,
                        branch=resolved_branch_by_run.get(rid),
                        tracked=tracked_by_run.get(rid, False),
                    )
                )

    # Only load lightweight CIJob columns for CI runs on the current page (skipping CIJob.data on single-attempt runs)
    page_ci_run_ids = [item.run_id for item in page_items if item.run_id in ci_runs_by_id]
    if include_cases and page_ci_run_ids:
        attempt_by_run = {
            rid: extract_run_attempt(ci_runs_by_id[rid].data)
            for rid in page_ci_run_ids
        }
        run_status_by_id = {
            rid: ci_runs_by_id[rid].status
            for rid in page_ci_run_ids
        }
        cases_by_run = await _load_workflow_case_stats_by_run(
            db,
            page_ci_run_ids,
            attempt_by_run,
            run_status_by_id=run_status_by_id,
        )
        for item in page_items:
            if item.run_id in cases_by_run:
                item.cases = cases_by_run[item.run_id]

    return WorkflowStatusPageResponse(
        items=page_items,
        total=total,
        page=page,
        page_size=page_size,
        stats=WorkflowStatusSummary(
            total=total,
            success=success_count,
            failure=failure_count,
            running=running_count,
        ),
        branches=available_branches,
        filter_enabled=apply_watch_filter,
        enabled_rule_count=len(active_rules),
    )


async def _load_workflow_case_stats_by_run(
    db: AsyncSession,
    run_ids: list[int],
    attempt_by_run: dict[int, int | None],
    *,
    run_status_by_id: dict[int, str | None] | None = None,
) -> dict[int, WorkflowCaseStats | None]:
    """Compute WorkflowCaseStats per run_id without reading CIJob.data for single-attempt runs."""
    if not run_ids:
        return {}

    single_attempt_ids: list[int] = []
    rerun_ids: list[int] = []
    for rid in run_ids:
        attempt = attempt_by_run.get(rid)
        if attempt is not None and attempt > 1:
            rerun_ids.append(rid)
        else:
            single_attempt_ids.append(rid)

    jobs_by_run: dict[int, list[Any]] = {rid: [] for rid in run_ids}
    if single_attempt_ids:
        rows = (
            await db.execute(
                select(
                    CIJob.run_id,
                    CIJob.job_name,
                    CIJob.status,
                    CIJob.conclusion,
                ).where(CIJob.run_id.in_(single_attempt_ids))
            )
        ).all()
        for row in rows:
            jobs_by_run.setdefault(row.run_id, []).append(row)

    if rerun_ids:
        valid_job_json = func.json_valid(CIJob.data)
        rows = (
            await db.execute(
                select(
                    CIJob.run_id,
                    CIJob.job_id,
                    CIJob.job_name,
                    CIJob.status,
                    CIJob.conclusion,
                    CIJob.started_at,
                    CIJob.completed_at,
                    case(
                        (valid_job_json, func.json_extract(CIJob.data, "$.run_attempt")),
                        else_=None,
                    ).label("job_run_attempt"),
                ).where(CIJob.run_id.in_(rerun_ids))
            )
        ).all()
        raw_rerun_rows: dict[int, list[Any]] = {rid: [] for rid in rerun_ids}
        job_attempts: dict[int, int | None] = {}
        for row in rows:
            raw_ja = _unquote_json_scalar(row.job_run_attempt)
            try:
                ja = int(raw_ja) if raw_ja is not None else None
            except ValueError:
                ja = None
            if row.job_id is not None:
                job_attempts[int(row.job_id)] = ja
            raw_rerun_rows.setdefault(row.run_id, []).append(row)
        for rid, run_rows in raw_rerun_rows.items():
            run_status = (run_status_by_id.get(rid) or "").strip().lower() if run_status_by_id else ""
            jobs_by_run[rid] = resolve_effective_run_jobs(
                run_rows,
                job_attempts=job_attempts,
                prefer_in_progress=bool(run_status and run_status != "completed"),
            )

    return {rid: _workflow_case_stats(jobs_by_run.get(rid, [])) for rid in run_ids}


def _branch_card_sort_key(card: WorkflowBranchCard) -> tuple[int, tuple[int, ...], str]:
    """Order branch cards: main -> main* custom -> releases/v* desc -> others asc."""
    return _branch_name_sort_key(card.branch)


@router.get("/workflow-status/branch-cards", response_model=WorkflowStatusBranchCardsResponse)
async def list_workflow_status_branch_cards(
    db: DbSession,
    _: CurrentUser,
    start_time: datetime | None = None,
    end_time: datetime | None = None,
    branch: str | None = None,
    max_runs_per_workflow: int = Query(20, ge=1, le=50),
):
    return await _workflow_branch_cards(db, start_time, end_time, branch, max_runs_per_workflow)


async def _workflow_branch_cards(
    db: AsyncSession, start_time: datetime | None, end_time: datetime | None,
    branch: str | None, max_runs_per_workflow: int, *, scope: tuple[Any, ...] = (),
):
    """按分支聚合展示已启用且开启「参与聚合」开关的规则所匹配的 Workflow 卡片（不限制分类，完全由规则决定）。"""
    watch_config = await get_watch_config(db)
    active_rules = [r for r in watch_config.rules if r.enabled]
    agg_rules = [r for r in active_rules if r.participateAggregation]
    if not agg_rules:
        return WorkflowStatusBranchCardsResponse(
            cards=[],
            aggregation_rule_count=0,
            total_branches=0,
            total_workflows=0,
            total_runs=0,
        )

    belonging_time = func.coalesce(CIResult.started_at, CIResult.created_at)
    base_conditions: list[Any] = [CIResult.deleted_at.is_(None), *scope]
    if start_time:
        base_conditions.append(belonging_time >= start_time)
    if end_time:
        base_conditions.append(belonging_time <= end_time)

    light_stmt = select(
        CIResult.id,
        CIResult.run_id,
        CIResult.workflow_name,
        CIResult.status,
        CIResult.conclusion,
        CIResult.event,
        CIResult.branch,
        CIResult.started_at,
        CIResult.created_at,
        CIResult.data,
    )
    if base_conditions:
        light_stmt = light_stmt.where(*base_conditions)
    light_stmt = light_stmt.order_by(belonging_time.desc(), CIResult.id.desc())
    light_rows = (await db.execute(light_stmt)).all()

    candidates: list[dict[str, Any]] = []
    candidate_meta: dict[int, dict[str, Any]] = {}
    for row in light_rows:
        payload = _json_object(row.data)
        raw_name = payload.get("name")
        display_name = str(raw_name).strip() if raw_name else row.workflow_name
        raw_event = payload.get("event")
        ev = str(raw_event).strip() if raw_event else row.event
        raw_path = payload.get("path")
        wf_path = str(raw_path).strip() if raw_path else None
        raw_branch = payload.get("head_branch")
        head_branch = str(raw_branch).strip() if raw_branch else row.branch
        if not any(
            rule_could_match_without_inputs(
                rule,
                workflow_name=row.workflow_name,
                display_name=display_name,
                workflow_path=wf_path,
                head_branch=head_branch,
                event=ev,
            )
            for rule in agg_rules
        ):
            continue

        raw_attempt = payload.get("run_attempt")
        try:
            run_attempt = int(raw_attempt) if raw_attempt is not None else None
        except (TypeError, ValueError):
            run_attempt = None

        raw_created = payload.get("created_at") or payload.get("run_started_at")
        parsed_created: datetime | None = None
        if isinstance(raw_created, str) and raw_created:
            try:
                parsed_created = datetime.fromisoformat(raw_created.replace("Z", "+00:00"))
            except ValueError:
                parsed_created = None

        candidates.append(
            {
                "run_id": row.run_id,
                "workflow_name": row.workflow_name,
                "display_name": display_name,
                "workflow_path": wf_path,
                "head_branch": head_branch,
                "event": ev,
                "status": row.status,
                "conclusion": row.conclusion,
                "run_attempt": run_attempt,
                "created_at": parsed_created or row.started_at or row.created_at,
                "stamped_renamed_branch": extract_renamed_branch(payload),
            }
        )
        candidate_meta[row.run_id] = {
            "workflow_name": row.workflow_name,
            "display_name": display_name,
            "workflow_path": wf_path,
            "head_branch": head_branch,
            "event": ev,
        }

    if not candidates:
        return WorkflowStatusBranchCardsResponse(
            cards=[],
            aggregation_rule_count=len(agg_rules),
            total_branches=0,
            total_workflows=0,
            total_runs=0,
        )

    need_input_rules = rules_need_inputs(active_rules)
    inputs_cache: dict[int, Any] = {}
    if need_input_rules and candidate_meta:
        # 交互式聚合视图只读本地 DB 缓存，不在 GET 请求中同步阻塞拉取 GitHub 日志。
        inputs_cache = await load_or_fetch_run_inputs(
            db,
            watch_config.defaultRepository or "",
            candidate_meta,
            fetch_missing=False,
        )

    branch_filters = _parse_branch_filters(branch)
    available_branch_map: dict[str, str] = {}
    grouped: dict[str, dict[str, dict[str, Any]]] = {}
    branch_is_custom: dict[str, bool] = {}
    total_matched_runs = 0

    for entry in candidates:
        rid = entry["run_id"]
        cached = inputs_cache.get(rid)
        wf_path = entry["workflow_path"] or (cached.workflow_path if cached else None)
        head_branch = entry["head_branch"] or (cached.head_branch if cached else None)
        ev = entry["event"] or (cached.event if cached else None)
        inputs_map = (
            cached.inputs_json
            if (cached and isinstance(cached.inputs_json, dict) and cached.inputs_json)
            else None
        )

        matched_all = match_watch_rules_for_run(
            watch_config,
            workflow_name=entry["workflow_name"],
            display_name=entry["display_name"],
            workflow_path=wf_path,
            head_branch=head_branch,
            event=ev,
            inputs=inputs_map,
        )
        matched_agg = [r for r in matched_all if r.participateAggregation]
        if not matched_agg:
            continue

        custom_branch = resolve_branch_alias_for_matched_rules(
            matched_agg,
            head_branch=head_branch,
            event=ev,
            inputs=inputs_map,
            run_name=entry["display_name"],
        )
        if not custom_branch:
            custom_branch = resolve_branch_alias_for_matched_rules(
                matched_all,
                head_branch=head_branch,
                event=ev,
                inputs=inputs_map,
                run_name=entry["display_name"],
            )
        if not custom_branch and entry.get("stamped_renamed_branch"):
            has_alias_rule = any(
                (r.branchAlias or "").strip()
                or any((tr.branchName or "").strip() for tr in r.trackingRules)
                for r in matched_all
            )
            if has_alias_rule:
                custom_branch = entry["stamped_renamed_branch"]

        if custom_branch:
            resolved_branch = custom_branch
            is_custom = True
        else:
            resolved_branch = _normalize_daily_failure_branch(head_branch) or (head_branch or "").strip() or "unknown"
            is_custom = False

        if resolved_branch and resolved_branch != "unknown":
            low = resolved_branch.lower()
            if low not in available_branch_map:
                available_branch_map[low] = resolved_branch

        if branch_filters and not _branch_matches_filters(resolved_branch, branch_filters):
            continue

        rule_display_name: str | None = None
        for r in matched_agg:
            dn = (r.displayName or "").strip()
            if dn and not is_workflow_file_pattern(r.workflowFile):
                rule_display_name = dn
                break

        wf_key = (entry["workflow_name"] or entry["display_name"] or "").strip() or f"run-{rid}"
        branch_bucket = grouped.setdefault(resolved_branch, {})
        branch_is_custom[resolved_branch] = branch_is_custom.get(resolved_branch, False) or is_custom
        wf_bucket = branch_bucket.get(wf_key)
        if wf_bucket is None:
            wf_bucket = {
                "workflow_key": wf_key,
                "workflow_name": entry["workflow_name"],
                "display_name": entry["workflow_name"] or entry["display_name"],
                "rule_display_name": rule_display_name,
                "run_ids": [],
                "total_runs": 0,
                "success_runs": 0,
                "failure_runs": 0,
                "running_runs": 0,
            }
            branch_bucket[wf_key] = wf_bucket
        elif not wf_bucket["rule_display_name"] and rule_display_name:
            wf_bucket["rule_display_name"] = rule_display_name

        wf_bucket["total_runs"] += 1
        total_matched_runs += 1
        concl = entry["conclusion"]
        st = entry["status"]
        if concl == "success":
            wf_bucket["success_runs"] += 1
        elif concl in ("skipped", "neutral"):
            pass
        elif st not in ("completed", "success"):
            wf_bucket["running_runs"] += 1
        else:
            wf_bucket["failure_runs"] += 1

        if len(wf_bucket["run_ids"]) < max_runs_per_workflow:
            wf_bucket["run_ids"].append(rid)

    available_branches = sorted(available_branch_map.values(), key=_branch_name_sort_key)

    included_run_ids = [
        rid
        for wf_map in grouped.values()
        for wf_bucket in wf_map.values()
        for rid in wf_bucket["run_ids"]
    ]
    if not included_run_ids:
        return WorkflowStatusBranchCardsResponse(
            cards=[],
            branches=available_branches,
            aggregation_rule_count=len(agg_rules),
            total_branches=0,
            total_workflows=0,
            total_runs=0,
        )

    entry_by_run_id = {entry["run_id"]: entry for entry in candidates}
    attempt_by_run = {
        rid: entry_by_run_id[rid]["run_attempt"]
        for rid in included_run_ids
        if rid in entry_by_run_id
    }
    run_status_by_id = {
        rid: entry_by_run_id[rid].get("status")
        for rid in included_run_ids
        if rid in entry_by_run_id
    }
    cases_by_run = await _load_workflow_case_stats_by_run(
        db,
        included_run_ids,
        attempt_by_run,
        run_status_by_id=run_status_by_id,
    )

    cards: list[WorkflowBranchCard] = []
    total_workflows = 0
    for branch_name, wf_map in grouped.items():
        wf_items: list[WorkflowBranchWorkflowSummary] = []
        success_wfs = 0
        failure_wfs = 0
        running_wfs = 0
        latest_branch_dt: datetime | None = None

        for wf_key in sorted(wf_map.keys(), key=lambda s: s.lower()):
            bucket = wf_map[wf_key]
            built_runs: list[WorkflowStatusRun] = []
            for rid in bucket["run_ids"]:
                entry = entry_by_run_id.get(rid)
                if entry is None:
                    continue
                disp = entry["display_name"]
                lowered = disp.lower()
                ev = entry["event"]
                if "(pr)" in lowered or ev == "pull_request":
                    cat = "PR"
                elif "(daily)" in lowered or "schedule daily" in lowered:
                    cat = "Daily"
                elif disp.startswith("Image") or "image build" in lowered:
                    cat = "Image"
                elif disp.startswith("Nightly-"):
                    cat = "scheduled"
                elif disp.startswith("Weekly"):
                    cat = "Weekly"
                elif "build" in lowered:
                    cat = "Image"
                else:
                    cat = "Other"
                pr_match = re.search(r"\(PR\)\s*#?(\d+)", disp, flags=re.IGNORECASE)
                pr_num = int(pr_match.group(1)) if pr_match else None
                built_runs.append(
                    WorkflowStatusRun(
                        run_id=rid,
                        workflow_name=entry["workflow_name"],
                        display_name=disp,
                        category=cat,
                        branch=branch_name,
                        pr_number=pr_num,
                        pr_url=_github_pr_url(pr_num),
                        status=entry["status"],
                        conclusion=entry["conclusion"],
                        created_at=entry["created_at"],
                        html_url=_github_run_url(rid),
                        cases=cases_by_run.get(rid),
                    )
                )
            if not built_runs:
                continue
            latest_run = built_runs[0]
            latest_state = _workflow_status_state(latest_run)
            if latest_state == "success":
                success_wfs += 1
            elif latest_state == "running":
                running_wfs += 1
            elif latest_state == "failure":
                failure_wfs += 1

            if latest_run.created_at is not None:
                cand_dt = latest_run.created_at
                if latest_branch_dt is None:
                    latest_branch_dt = cand_dt
                else:
                    lhs = cand_dt.astimezone(UTC).replace(tzinfo=None) if cand_dt.tzinfo else cand_dt
                    rhs = latest_branch_dt.astimezone(UTC).replace(tzinfo=None) if latest_branch_dt.tzinfo else latest_branch_dt
                    if lhs > rhs:
                        latest_branch_dt = cand_dt

            wf_items.append(
                WorkflowBranchWorkflowSummary(
                    workflow_key=bucket["workflow_key"],
                    workflow_name=bucket["workflow_name"],
                    display_name=bucket["display_name"],
                    rule_display_name=bucket["rule_display_name"],
                    latest_run=latest_run,
                    runs=built_runs,
                    total_runs=bucket["total_runs"],
                    success_runs=bucket["success_runs"],
                    failure_runs=bucket["failure_runs"],
                    running_runs=bucket["running_runs"],
                )
            )

        if not wf_items:
            continue
        total_workflows += len(wf_items)
        cards.append(
            WorkflowBranchCard(
                branch=branch_name,
                is_custom_branch=branch_is_custom.get(branch_name, False),
                workflows=wf_items,
                total_workflows=len(wf_items),
                success_workflows=success_wfs,
                failure_workflows=failure_wfs,
                running_workflows=running_wfs,
                latest_created_at=latest_branch_dt,
            )
        )

    cards.sort(key=_branch_card_sort_key)
    return WorkflowStatusBranchCardsResponse(
        cards=cards,
        branches=available_branches,
        aggregation_rule_count=len(agg_rules),
        total_branches=len(cards),
        total_workflows=total_workflows,
        total_runs=total_matched_runs,
    )


def _count_archive_item_states(
    items: list[WorkflowBranchArchiveItem],
) -> tuple[int, int, int]:
    success_count = 0
    failure_count = 0
    running_count = 0
    for item in items:
        concl = (item.conclusion or "").lower()
        st = (item.status or "").lower()
        if concl == "success":
            success_count += 1
        elif concl in ("skipped", "neutral"):
            pass
        elif st not in ("completed", "success"):
            running_count += 1
        else:
            failure_count += 1
    return success_count, failure_count, running_count


async def _sync_branch_archives_with_live_runs(
    db: AsyncSession,
    rows: list[CIBranchCardArchive],
) -> None:
    """Hydrate archived runs with live CIResult/CIJob status & cases and lazily persist updates.

    - Keeps the archived list of `run_id`s immutable (external card offline/replace/new runs
      never alter an archive).
    - When an archived `run_id` still exists in `ci_results`, updates its `status`, `conclusion`,
      and `cases`, recomputes summary counters, and writes the refreshed snapshot back to
      `ci_branch_card_archives` if anything changed (so terminal outcomes survive later retention
      cleanup of `ci_results`).
    - When an archived `run_id` has been purged or deleted from `ci_results`, falls back to the
      stored snapshot untouched.
    """
    if not rows:
        return

    parsed_by_row: dict[int, list[WorkflowBranchArchiveItem]] = {}
    run_ids_set: set[int] = set()
    for row in rows:
        raw_items = row.items_json if isinstance(row.items_json, list) else []
        parsed: list[WorkflowBranchArchiveItem] = []
        for raw in raw_items:
            try:
                item = WorkflowBranchArchiveItem.model_validate(raw)
            except Exception:  # noqa: BLE001
                continue
            parsed.append(item)
            if item.run_id:
                run_ids_set.add(int(item.run_id))
        parsed_by_row[id(row)] = parsed

    if not run_ids_set:
        return

    live_res = await db.execute(
        select(CIResult.run_id, CIResult.status, CIResult.conclusion, CIResult.data).where(
            CIResult.run_id.in_(sorted(run_ids_set))
        )
    )
    live_rows = live_res.all() if hasattr(live_res, "all") else []
    if not live_rows:
        return

    live_by_run_id: dict[int, tuple[str | None, str | None, int | None]] = {
        int(rid): (st, concl, extract_run_attempt(raw_data))
        for rid, st, concl, raw_data in live_rows
    }
    existing_run_ids = list(live_by_run_id.keys())
    attempt_by_run = {rid: info[2] for rid, info in live_by_run_id.items()}
    run_status_by_id = {rid: info[0] for rid, info in live_by_run_id.items()}
    cases_by_run = await _load_workflow_case_stats_by_run(
        db,
        existing_run_ids,
        attempt_by_run,
        run_status_by_id=run_status_by_id,
    )

    any_dirty = False
    for row in rows:
        items = parsed_by_row.get(id(row)) or []
        if not items:
            continue
        updated_items: list[WorkflowBranchArchiveItem] = []
        for item in items:
            live = live_by_run_id.get(int(item.run_id)) if item.run_id else None
            if live is None:
                updated_items.append(item)
                continue
            live_status, live_conclusion, _ = live
            live_cases = cases_by_run.get(int(item.run_id))
            updated_items.append(
                item.model_copy(
                    update={
                        "status": live_status or item.status,
                        "conclusion": live_conclusion,
                        "cases": live_cases if live_cases is not None else item.cases,
                    }
                )
            )

        success_count, failure_count, running_count = _count_archive_item_states(updated_items)
        next_items_json = [item.model_dump(mode="json") for item in updated_items]
        next_total = len(next_items_json)
        if (
            row.items_json != next_items_json
            or int(row.total_workflows or 0) != next_total
            or int(row.success_workflows or 0) != success_count
            or int(row.failure_workflows or 0) != failure_count
            or int(row.running_workflows or 0) != running_count
        ):
            row.items_json = next_items_json
            row.total_workflows = next_total
            row.success_workflows = success_count
            row.failure_workflows = failure_count
            row.running_workflows = running_count
            any_dirty = True

    if any_dirty:
        try:
            await db.commit()
        except Exception as exc:  # noqa: BLE001
            await db.rollback()
            logger.warning("Failed to persist refreshed branch archive snapshot: %s", exc)


def _serialize_branch_archive(row: CIBranchCardArchive) -> WorkflowBranchArchiveRecord:
    raw_items = row.items_json if isinstance(row.items_json, list) else []
    parsed_items: list[WorkflowBranchArchiveItem] = []
    for item in raw_items:
        try:
            parsed_items.append(WorkflowBranchArchiveItem.model_validate(item))
        except Exception:  # noqa: BLE001
            continue
    archived_at = row.archived_at
    if archived_at is not None and archived_at.tzinfo is None:
        archived_at = archived_at.replace(tzinfo=UTC)
    return WorkflowBranchArchiveRecord(
        id=row.id,
        branch=row.branch,
        is_custom_branch=bool(row.is_custom_branch),
        title=row.title,
        note=row.note,
        total_workflows=int(row.total_workflows or len(parsed_items)),
        success_workflows=int(row.success_workflows or 0),
        failure_workflows=int(row.failure_workflows or 0),
        running_workflows=int(row.running_workflows or 0),
        items=parsed_items,
        archived_by=row.archived_by,
        archived_at=archived_at or datetime.now(UTC),
    )


@router.post("/workflow-status/branch-archives", response_model=WorkflowBranchArchiveRecord, status_code=status.HTTP_201_CREATED)
async def create_workflow_branch_archive(
    payload: WorkflowBranchArchiveCreateRequest,
    db: DbSession,
    current_user: CurrentUser,
):
    """归档分支聚合卡片当前展示的 Workflow 快照到数据库。"""
    branch = payload.branch.strip()
    if not branch:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="分支名不能为空")

    success_count, failure_count, running_count = _count_archive_item_states(payload.items)
    serialized_items = [item.model_dump(mode="json") for item in payload.items]

    row = CIBranchCardArchive(
        branch=branch[:255],
        is_custom_branch=bool(payload.is_custom_branch),
        title=(payload.title or "").strip()[:255] or None,
        note=(payload.note or "").strip()[:500] or None,
        total_workflows=len(serialized_items),
        success_workflows=success_count,
        failure_workflows=failure_count,
        running_workflows=running_count,
        items_json=serialized_items,
        archived_by=getattr(current_user, "username", None),
        archived_at=datetime.now(UTC).replace(tzinfo=None),
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    await _sync_branch_archives_with_live_runs(db, [row])
    return _serialize_branch_archive(row)


@router.get("/workflow-status/branch-archives", response_model=WorkflowBranchArchiveListResponse)
async def list_workflow_branch_archives(
    db: DbSession,
    _: CurrentUser,
    branch: str | None = None,
    keyword: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    """分页查询分支聚合历史归档快照列表（对库中仍存在的 run 自动同步最新状态与用例数）。"""
    conditions = []
    branch_clean = (branch or "").strip()
    if branch_clean:
        conditions.append(CIBranchCardArchive.branch == branch_clean)
    kw = (keyword or "").strip()
    if kw:
        pattern = f"%{kw}%"
        conditions.append(
            or_(
                CIBranchCardArchive.branch.ilike(pattern),
                CIBranchCardArchive.title.ilike(pattern),
                CIBranchCardArchive.note.ilike(pattern),
                CIBranchCardArchive.archived_by.ilike(pattern),
                cast(CIBranchCardArchive.items_json, String).ilike(pattern),
            )
        )

    count_stmt = select(func.count(CIBranchCardArchive.id))
    list_stmt = select(CIBranchCardArchive)
    if conditions:
        count_stmt = count_stmt.where(*conditions)
        list_stmt = list_stmt.where(*conditions)

    total = int((await db.execute(count_stmt)).scalar() or 0)
    rows = list(
        (
            await db.execute(
                list_stmt.order_by(CIBranchCardArchive.archived_at.desc(), CIBranchCardArchive.id.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        ).scalars().all()
    )
    await _sync_branch_archives_with_live_runs(db, rows)
    branch_rows = (
        await db.execute(
            select(CIBranchCardArchive.branch).distinct().order_by(CIBranchCardArchive.branch.asc())
        )
    ).scalars().all()

    return WorkflowBranchArchiveListResponse(
        items=[_serialize_branch_archive(r) for r in rows],
        total=total,
        page=page,
        page_size=page_size,
        branches=[str(b) for b in branch_rows if b],
    )


@router.delete("/workflow-status/branch-archives/{archive_id}")
async def delete_workflow_branch_archive(
    archive_id: int,
    db: DbSession,
    current_user: CurrentUser,
):
    """删除一条分支聚合历史归档（归档人或管理员可删除）。"""
    row = await db.get(CIBranchCardArchive, archive_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="归档记录不存在")
    role = str(getattr(current_user, "role", "") or "").lower()
    username = getattr(current_user, "username", None)
    if role not in ("admin", "super_admin") and row.archived_by != username:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="仅管理员或归档人可删除该记录")
    await db.delete(row)
    await db.commit()
    return {"deleted": True, "id": archive_id}


@router.post("/workflow-status/sync")
async def trigger_workflow_status_sync(
    db: DbSession,
    _: CurrentUser,
):
    """立即触发一次 CI 采集任务（按关注配置的仓库、历史窗口与启用规则），完成后由前端自动刷新。"""
    from sqlalchemy import text

    from infrastructure.tasks.task_manager import TaskManager

    watch_cfg = await get_watch_config(db)
    repo_str = (watch_cfg.defaultRepository or "").strip()
    active_rules = [r for r in watch_cfg.rules if r.enabled]
    if not repo_str or not active_rules:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="请先在关注配置中设置代码仓并启用至少一条 Workflow 规则",
        )

    params = {
        "days_back": settings.CI_SYNC_DAYS_BACK,
        "use_db_sync_window": True,
        "max_runs": settings.CI_SYNC_MAX_RUNS_PER_WORKFLOW,
        "force_full_refresh": False,
    }
    task_id = await TaskManager.create_task(
        db,
        "ci_sync",
        params,
        "ci_sync:active",
        required_capability="python",
        priority=10,
    )
    await db.commit()

    already_running = False
    if task_id is None:
        already_running = True
        active_row = (
            await db.execute(
                text("""
                    SELECT id FROM collection_tasks
                    WHERE task_type = 'ci_sync' AND status IN ('pending', 'running')
                    ORDER BY id DESC
                    LIMIT 1
                """)
            )
        ).mappings().first()
        task_id = int(active_row["id"]) if active_row else None

    return {
        "success": True,
        "already_running": already_running,
        "task_id": task_id,
        "message": (
            "已有采集任务正在执行，完成后将自动刷新"
            if already_running
            else "已触发立即采集，入库完成后将自动刷新"
        ),
    }


@router.post("/workflow-status/refresh-active")
async def refresh_active_workflow_runs(
    db: DbSession,
    _: CurrentUser,
    limit: int = Query(20, ge=1, le=50),
):
    """刷新已采集的非成功活跃 Run（不做新 Run 发现采集，已成功 Run 直接跳过）。"""
    return await refresh_active_runs_from_github(db, limit=limit)


@router.post("/workflow-status/delete")
async def delete_workflow_status_runs(
    payload: WorkflowStatusDeleteRequest,
    db: DbSession,
    current_user: CurrentAdminUser,
):
    """批量标记删除指定的 Workflow Run（软删除），同步标记其关联失败追踪记录，从列表/失败追踪/综合报告中排除（需管理员）。"""
    unique_ids = sorted({int(rid) for rid in payload.run_ids if rid})
    if not unique_ids:
        return {"deleted_runs": 0, "deleted_jobs": 0, "deleted_failures": 0}

    now = datetime.now(UTC).replace(tzinfo=None)
    actor = getattr(current_user, "username", None)
    rr = await db.execute(
        update(CIResult)
        .where(CIResult.run_id.in_(unique_ids), CIResult.deleted_at.is_(None))
        .values(deleted_at=now, deleted_by=actor)
        .execution_options(synchronize_session="fetch")
    )
    fr = await db.execute(
        update(DailyFailureRecord)
        .where(DailyFailureRecord.run_id.in_(unique_ids), DailyFailureRecord.deleted_at.is_(None))
        .values(deleted_at=now, deleted_by=actor)
        .execution_options(synchronize_session="fetch")
    )
    await db.commit()
    return {
        "deleted_runs": int(getattr(rr, "rowcount", 0) or 0),
        "deleted_jobs": 0,
        "deleted_failures": int(getattr(fr, "rowcount", 0) or 0),
    }


@router.get("/workflow-status/deleted", response_model=WorkflowStatusDeletedPageResponse)
async def list_deleted_workflow_status_runs(
    db: DbSession,
    _: CurrentAdminUser,
    keyword: str | None = Query(None, description="按 Run ID / Workflow / 分支筛选"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
):
    """查询已标记删除的 Workflow Run 分页列表（回收站，仅管理员可见）。"""
    conditions: list[Any] = [CIResult.deleted_at.isnot(None)]
    kw = (keyword or "").strip().lower()
    if kw:
        conditions.append(
            or_(
                cast(CIResult.run_id, String).contains(kw, autoescape=True),
                func.lower(func.coalesce(CIResult.workflow_name, "")).contains(kw, autoescape=True),
                func.lower(func.coalesce(CIResult.branch, "")).contains(kw, autoescape=True),
                func.lower(func.coalesce(CIResult.deleted_by, "")).contains(kw, autoescape=True),
            )
        )

    total = int(
        (await db.execute(select(func.count(CIResult.id)).where(*conditions))).scalar_one() or 0
    )
    offset = (page - 1) * page_size
    rows = list(
        (
            await db.execute(
                select(CIResult)
                .where(*conditions)
                .order_by(CIResult.deleted_at.desc(), CIResult.id.desc())
                .offset(offset)
                .limit(page_size)
            )
        ).scalars().all()
    )
    items = [
        _build_workflow_status_run(
            run,
            display_name=_workflow_run_display_name(run),
            cases=None,
        )
        for run in rows
    ]
    return WorkflowStatusDeletedPageResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
    )


@router.post("/workflow-status/restore")
async def restore_workflow_status_runs(
    payload: WorkflowStatusRestoreRequest,
    db: DbSession,
    _: CurrentAdminUser,
):
    """恢复已标记删除的 Workflow Run，默认同步恢复随该 Run 一同级联删除的失败追踪记录。"""
    unique_ids = sorted({int(rid) for rid in payload.run_ids if rid})
    if not unique_ids:
        return {"restored_runs": 0, "restored_failures": 0}

    deleted_runs = list(
        (
            await db.execute(
                select(CIResult).where(
                    CIResult.run_id.in_(unique_ids),
                    CIResult.deleted_at.isnot(None),
                )
            )
        ).scalars().all()
    )
    if not deleted_runs:
        return {"restored_runs": 0, "restored_failures": 0}

    deleted_at_by_run: dict[int, datetime | None] = {}
    for run in deleted_runs:
        deleted_at_by_run[int(run.run_id)] = run.deleted_at
        run.deleted_at = None
        run.deleted_by = None

    restored_failures = 0
    if payload.restore_failures:
        candidate_failures = list(
            (
                await db.execute(
                    select(DailyFailureRecord).where(
                        DailyFailureRecord.run_id.in_(list(deleted_at_by_run.keys())),
                        DailyFailureRecord.deleted_at.isnot(None),
                    )
                )
            ).scalars().all()
        )
        for rec in candidate_failures:
            run_del = deleted_at_by_run.get(int(rec.run_id))
            rec_del = rec.deleted_at
            # 仅自动恢复随该 Workflow 级联删除的失败记录（同次操作时间戳相差 <= 2s）；
            # 若此前已单独标记删除某条失败记录，则仍保留在每日失败追踪回收站中。
            if run_del is None or rec_del is None:
                continue
            r_naive = run_del.replace(tzinfo=None) if run_del.tzinfo else run_del
            f_naive = rec_del.replace(tzinfo=None) if rec_del.tzinfo else rec_del
            if abs((f_naive - r_naive).total_seconds()) <= 2:
                rec.deleted_at = None
                rec.deleted_by = None
                restored_failures += 1

    await db.commit()
    return {
        "restored_runs": len(deleted_runs),
        "restored_failures": restored_failures,
    }


@router.get("/runs/{run_id}/live-status", response_model=WorkflowStatusRun)
async def get_run_live_status(
    run_id: int,
    db: DbSession,
    _: CurrentUser,
):
    """实时刷新单个已采集 CI Run 并完整落库 CIResult/CIJob 及失败追踪（已成功 Run 直接跳过 GitHub 请求）。"""
    try:
        run, all_jobs, _, _ = await refresh_single_run_from_github(db, run_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"GitHub 刷新失败: {exc}") from exc

    effective_jobs = resolve_effective_run_jobs(
        all_jobs,
        prefer_in_progress=(run.status or "").lower() != "completed",
    )
    return _build_workflow_status_run(
        run,
        display_name=_workflow_run_display_name(run),
        cases=_workflow_case_stats(effective_jobs),
    )


def _resolve_ci_run_repository(run: CIResult, fallback_repo: str) -> str:
    if run.data:
        try:
            payload = json.loads(run.data)
            if isinstance(payload, dict):
                repo_obj = payload.get("repository")
                if isinstance(repo_obj, dict) and isinstance(repo_obj.get("full_name"), str):
                    full_name = repo_obj["full_name"].strip()
                    if "/" in full_name:
                        return full_name
                html_url = payload.get("html_url")
                if isinstance(html_url, str):
                    match = re.search(r"github\.com/([^/]+/[^/]+)/actions/runs/", html_url)
                    if match:
                        return match.group(1)
        except (ValueError, TypeError):
            pass
    return fallback_repo


@router.post("/runs/{run_id}/rerun-failed-jobs")
async def rerun_ci_run_failed_jobs(
    run_id: int,
    db: DbSession,
    current_user: CurrentUser,
):
    """联动 Actions 模块重跑指定 CI Run 的失败用例，并在 Actions 操作日志留痕。"""
    from services.ci_workflow_watch import get_watch_config
    from workflow_actions.service import rerun_ci_failed_jobs

    run = (
        await db.execute(select(CIResult).where(CIResult.run_id == run_id))
    ).scalar_one_or_none()
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"未找到 Run #{run_id}")

    if run.status != "completed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="该 Workflow Run 仍在运行中，暂不支持重跑失败用例",
        )

    all_jobs = list(
        (await db.execute(select(CIJob).where(CIJob.run_id == run_id))).scalars().all()
    )
    effective_jobs = resolve_effective_run_jobs(
        all_jobs,
        prefer_in_progress=(run.status or "").lower() != "completed",
    )
    cases = _workflow_case_stats(effective_jobs)
    has_failure = (cases.failure > 0) or (run.conclusion in ("failure", "timed_out", "cancelled"))
    if not has_failure:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="该 Workflow Run 没有需要重跑的失败用例",
        )

    default_repo = f"{settings.GITHUB_OWNER}/{settings.GITHUB_REPO}"
    try:
        watch_cfg = await get_watch_config(db)
        if watch_cfg.defaultRepository and "/" in watch_cfg.defaultRepository:
            default_repo = watch_cfg.defaultRepository.strip()
    except Exception:  # noqa: BLE001
        pass

    repository = _resolve_ci_run_repository(run, default_repo)
    workflow_label = _workflow_run_display_name(run) or run.workflow_name

    try:
        result = await rerun_ci_failed_jobs(
            db,
            current_user,
            repository=repository,
            run_id=run_id,
            workflow_label=workflow_label,
            failed_count=cases.failure,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    if not result["success"]:
        code = result.get("status_code")
        http_status = code if isinstance(code, int) and 400 <= code < 600 else status.HTTP_502_BAD_GATEWAY
        raise HTTPException(
            status_code=http_status,
            detail=result.get("output") or "GitHub 失败用例重跑请求失败（已记录到 Actions 操作日志）",
        )

    # Best-effort refresh so status immediately reflects queued/in_progress if GitHub updated it.
    try:
        await refresh_single_run_from_github(db, run_id)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Post-rerun refresh skipped for run %s: %s", run_id, exc)

    return {
        "success": True,
        "run_id": run_id,
        "repository": repository,
        "workflow": workflow_label,
        "status_code": result.get("status_code"),
        "action_log_id": result.get("action_log_id"),
        "run_url": result.get("run_url"),
        "message": f"已提交 Run #{run_id} 的失败用例重跑，并已记录到 Actions 操作日志",
    }

@router.post("/sync", response_model=CISyncResponse)
async def trigger_sync(
    current_user: CurrentSuperAdminUser,
    days_back: int = Query(default=7, ge=1, le=90),
    max_runs_per_workflow: int = Query(default=100, ge=1, le=1000),
    force_full_refresh: bool = Query(default=False),
):
    """Enqueue a durable CI sync task for a Collector worker."""
    from infrastructure.db.base import SessionLocal
    from infrastructure.tasks.task_manager import TaskManager

    async with SessionLocal() as db:
        task_id = await TaskManager.create_task(
            db,
            "ci_sync",
            {
                "days_back": days_back,
                "max_runs": max_runs_per_workflow,
                "force_full_refresh": force_full_refresh,
            },
            "ci_sync:active",
            required_capability="python",
            priority=10,
        )
        await db.commit()

    if task_id is None:
        return CISyncResponse(success=False, message="An equivalent CI sync task is already queued", collected_count=0)
    return CISyncResponse(
        success=True,
        message=f"CI sync task {task_id} queued; check progress via the task status API",
        collected_count=0,
    )

@router.get("/sync/progress")
async def get_sync_progress_info(
    task_id: int | None = Query(None, ge=1, description="指定查询的 ci_sync 任务 ID"),
):
    """Return the specified or latest durable CI sync task status."""
    from sqlalchemy import text

    from infrastructure.db.base import SessionLocal

    async with SessionLocal() as db:
        if task_id is not None:
            row = (await db.execute(text("""
                SELECT
                    id,
                    status,
                    checkpoint_data,
                    last_error,
                    created_at,
                    CASE
                        WHEN status IN ('completed', 'failed', 'dead') THEN updated_at
                        ELSE NULL
                    END AS completed_at
                FROM collection_tasks
                WHERE id = :task_id AND task_type = 'ci_sync'
                LIMIT 1
            """), {"task_id": task_id})).mappings().first()
        else:
            row = (await db.execute(text("""
                SELECT
                    id,
                    status,
                    checkpoint_data,
                    last_error,
                    created_at,
                    CASE
                        WHEN status IN ('completed', 'failed', 'dead') THEN updated_at
                        ELSE NULL
                    END AS completed_at
                FROM collection_tasks
                WHERE task_type = 'ci_sync'
                ORDER BY id DESC
                LIMIT 1
            """))).mappings().first()
    if not row:
        return {"status": "idle", "task_id": None, "error_message": None}
    checkpoint = row["checkpoint_data"] or {}
    if isinstance(checkpoint, str):
        try:
            checkpoint = json.loads(checkpoint)
        except json.JSONDecodeError:
            checkpoint = {}
    if not isinstance(checkpoint, dict):
        checkpoint = {}
    return {
        "status": row["status"],
        "task_id": row["id"],
        "checkpoint": checkpoint,
        "progress_percentage": checkpoint.get("progress_percentage", 0),
        "total_workflows": checkpoint.get("total_workflows", 0),
        "completed_workflows": checkpoint.get("completed_workflows", 0),
        "current_workflow": checkpoint.get("current_workflow"),
        "total_collected": checkpoint.get("total_collected", 0),
        "workflow_details": checkpoint.get("workflow_details", {}),
        "error_message": row["last_error"] or checkpoint.get("error_message"),
        "created_at": row["created_at"],
        "completed_at": row["completed_at"],
    }

# ============ CI 每日综合报错报告（失败详情为核心，支持 PDF / Excel 导出）===========

def _report_log_access(
    request: Request,
    collect_raw_logs: bool = Query(False, description="同时抓取原始日志（需单独授权）"),
) -> bool:
    if collect_raw_logs:
        require(request, "ci.report.collect")
    return collect_raw_logs


@router.get("/reports/comprehensive")
async def get_comprehensive_report(
    db: DbSession,
    start: str | None = Query(default=None, description="窗口起始，北京时间 'YYYY-MM-DD HH:MM'；缺省默认昨日 20:00"),
    end: str | None = Query(default=None, description="窗口结束，北京时间 'YYYY-MM-DD HH:MM'；缺省默认当日 09:00"),
    all_time: bool = Query(default=False, description="为 true 时查询全部保留周期内的数据"),
    hardware: str | None = Query(default=None, description="硬件过滤（如 A3），缺省全部"),
    branch: str | None = Query(default=None, description="分支过滤（支持逗号分隔多选，如 main,releases/v0.34.0），缺省全部"),
    collect_raw_logs: bool = Depends(_report_log_access),
    include_charts: bool = Query(default=False, description="是否同步生成 matplotlib base64 图表（前端页面默认关闭以提速）"),
):
    """聚合指定时间窗口内的 CI 综合报告数据。"""
    from reporting.ci_daily_report_builder import (
        CIDailyReportBuilder,
        ReportRequest,
        parse_window,
    )

    try:
        start_utc, end_utc = parse_window(start, end)
        request = ReportRequest(
            start_utc=start_utc,
            end_utc=end_utc,
            hardware=hardware,
            branch=branch,
            all_time=all_time,
        )
        builder = CIDailyReportBuilder(db)
        report = await builder.build_report(request)
        if collect_raw_logs:
            report = await builder.collect_raw_logs(report)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except Exception as e:
        logger.exception("Failed to build CI comprehensive report")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"构建综合报告失败: {e}",
        )

    charts: dict[str, Any] = {}
    if include_charts:
        try:
            from reporting.ci_report_charts import render_report_charts

            charts = render_report_charts(report)
        except Exception as e:
            logger.warning("render CI report charts failed: %s", e)
    report["charts"] = charts
    return report


# ============ Failure Analysis API ============

def _analysis_view(request: Request, analysis) -> FailureAnalysisResponse:
    result = FailureAnalysisResponse.model_validate(analysis)
    if "ci.failure.trace" not in getattr(request.state, "grants", ()):
        result = result.model_copy(update={"agent_trace": None, "error_detail": None})
    return result


@router.post("/failure-analysis/analyze/{job_id}", response_model=FailureAnalysisResponse)
async def analyze_failed_job(
    job_id: int,
    request: Request,
    current_user: CurrentAdminUser,
    db: DbSession,
    force: bool = Query(default=False, description="强制重新分析"),
):
    """触发失败分析（异步后台执行，立即返回，前端轮询 GET 接口获取结果）"""
    analysis = await _queue_failed_job(job_id, current_user, db, force, batch=False)
    return _analysis_view(request, analysis)


async def _queue_failed_job(job_id: int, current_user, db: DbSession, force: bool, *, batch: bool):
    from failure_analysis.failure_analysis import FailureAnalysisService
    from infrastructure.persistence.models import CIJob, JobFailureAnalysis

    # 1. 验证 job 存在
    stmt = select(CIJob).where(CIJob.job_id == job_id)
    result = await db.execute(stmt)
    job = result.scalar_one_or_none()
    if not job:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"CIJob with job_id={job_id} not found")
    if job.conclusion not in (
        "failure",
        "timed_out",
        "startup_failure",
        "cancelled",
    ):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Job conclusion is '{job.conclusion}', not a failed job")

    run_result = await db.execute(select(CIResult.workflow_name).where(CIResult.run_id == job.run_id))
    canonical_workflow_name = run_result.scalar_one_or_none() or job.workflow_name

    # 2. 检查已有记录
    existing_stmt = select(JobFailureAnalysis).where(
        JobFailureAnalysis.job_id == job_id
    ).order_by(JobFailureAnalysis.id.desc()).limit(1)
    existing_result = await db.execute(existing_stmt)
    existing = existing_result.scalar_one_or_none()
    if existing and existing.workflow_name != canonical_workflow_name:
        existing.workflow_name = canonical_workflow_name
    service = FailureAnalysisService()

    # 2a. 分析进行中 → 直接返回，让前端轮询（force 也不允许重复提交）
    if existing and existing.analysis_status == "analyzing":
        return existing

    # 2b. 已完成且非 force → 直接返回缓存
    if existing and existing.analysis_status in ("completed", "reused") and not force:
        changed = await service._sync_problem_category_to_daily_failure(
            db,
            job_id=job_id,
            run_id=job.run_id,
            workflow_name=canonical_workflow_name,
            job_name=job.job_name,
            is_ci_issue=service._extract_ledger_is_ci_issue(existing),
        )
        if changed:
            await db.commit()
        return existing

    # 2c. 触发新分析前先校验「分析模型」是否已配置，未配置直接提示
    from services.ci_agent_config import resolve_ci_agent_runtime_config

    try:
        provider_cfg, _ = await resolve_ci_agent_runtime_config(db)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    # 3. 创建或复用 "analyzing" 占位记录，立即返回。强制重跑时
    # 保留行 ID 供轮询，撤销旧报告的分享。
    fingerprint = service.compute_failure_fingerprint(job)
    if existing:
        # Reusing the row must not expose a new report via a previous capability.
        from iam.models import ReportShare
        await db.execute(delete(ReportShare).where(ReportShare.target == f"ci:{existing.id}"))
        placeholder = existing
        placeholder.analysis_status = "analyzing"
        placeholder.analysis_phase = "queued"
        placeholder.llm_provider = provider_cfg["provider"]
        placeholder.llm_model = provider_cfg["default_model"]
        placeholder.error_message = None
        placeholder.error_category = None
        placeholder.error_phase = None
        placeholder.error_detail = None
        placeholder.next_retry_at = None
        placeholder.quality_status = "unknown"
        placeholder.quality_issues = None
        placeholder.report_source = None
        placeholder.phase_durations = None
        placeholder.failure_fingerprint = fingerprint
        placeholder.agent_trace = []
        placeholder.agent_steps = 0
        placeholder.evidence_ledger = None
        placeholder.validation_result = None
        placeholder.reused_analysis_id = None
        placeholder.report_file_path = None
        placeholder.pdf_file_path = None
        placeholder.problem_category = None
        placeholder.root_cause_summary = None
        placeholder.improvement_measures_summary = None
    else:
        placeholder = JobFailureAnalysis(
            job_id=job_id,
            run_id=job.run_id,
            workflow_name=canonical_workflow_name,
            job_name=job.job_name,
            failure_date=job.completed_at or datetime.now(UTC),
            failure_fingerprint=fingerprint,
            llm_provider=provider_cfg["provider"],
            llm_model=provider_cfg["default_model"],
            analysis_status="analyzing",
            analysis_phase="queued",
            agent_trace=[],
            agent_steps=0,
        )
        db.add(placeholder)
    await db.commit()
    await db.refresh(placeholder)

    # 4. Enqueue durable analysis work for a Collector worker.  The job ID is
    # the stable dedupe identity; a random suffix allowed concurrent clicks to
    # enqueue duplicate analyses for the same GitHub job and race on one row.
    from infrastructure.tasks.task_manager import TaskManager

    await TaskManager.requeue_or_create(
        db,
        "failure_analysis",
        {"job_id": job_id, "force": force, "triggered_by": "manual",
         "actor_id": current_user.id, "analysis_id": placeholder.id, "batch": batch},
        f"failure_analysis:{job_id}",
        required_capability="python",
        priority=20,
    )
    await db.commit()
    # Preserve the existing API contract: the caller receives the durable
    # placeholder and can poll the normal analysis endpoint for completion.
    return placeholder


@router.post("/daily-failures/batch-analyze")
async def batch_analyze_daily_failures(
    current_user: CurrentAdminUser,
    db: DbSession,
    ids: list[int] = Query(..., description="要分析的每日失败记录 ID"),
):
    """Queue failure analysis for explicitly selected daily failure rows."""
    if not ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="ids 不能为空",
        )
    unique_ids = list(dict.fromkeys(ids))
    if len(unique_ids) > 50:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="单次最多分析 50 条记录",
        )

    result = await db.execute(
        select(DailyFailureRecord).where(
            DailyFailureRecord.id.in_(unique_ids),
            DailyFailureRecord.deleted_at.is_(None),
        )
    )
    records = result.scalars().all()
    if len(records) != len(unique_ids):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="部分每日失败记录不存在",
        )

    queued = 0
    analyzing = 0
    completed = 0
    skipped = 0
    errors: list[str] = []
    seen_job_ids: set[int] = set()
    for record in records:
        if not record.job_id or record.job_id in seen_job_ids:
            skipped += 1
            continue
        seen_job_ids.add(record.job_id)
        try:
            analysis = await _queue_failed_job(
                record.job_id,
                current_user,
                db,
                False,
                batch=True,
            )
            if analysis.analysis_status in ("completed", "reused"):
                completed += 1
            elif analysis.analysis_status == "analyzing" and analysis.analysis_phase != "queued":
                analyzing += 1
            else:
                queued += 1
        except HTTPException as exc:
            skipped += 1
            errors.append(f"{record.job_name}: {exc.detail}")

    return {
        "success": True,
        "selected": len(unique_ids),
        "queued": queued,
        "analyzing": analyzing,
        "completed": completed,
        "skipped": skipped,
        "errors": errors[:10],
    }


@router.post("/failure-analysis/cancel/{job_id}")
async def cancel_analysis(
    job_id: int,
    current_user: CurrentAdminUser,
    db: DbSession,
):
    """取消正在进行的失败分析"""
    from infrastructure.persistence.models import JobFailureAnalysis

    stmt = select(JobFailureAnalysis).where(
        JobFailureAnalysis.job_id == job_id,
        JobFailureAnalysis.analysis_status == "analyzing",
    )
    result = await db.execute(stmt)
    analysis = result.scalar_one_or_none()

    if not analysis:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="没有正在进行的分析任务",
        )

    if current_user.role not in {"admin", "super_admin"}:
        import json

        params = (await db.execute(text(
            "SELECT task_params FROM collection_tasks WHERE task_type = 'failure_analysis' "
            "AND dedupe_key = :key AND status IN ('pending', 'running') ORDER BY id DESC LIMIT 1"
        ), {"key": f"failure_analysis:{job_id}"})).scalar_one_or_none()
        if isinstance(params, str):
            params = json.loads(params)
        if not params or params.get("actor_id") != current_user.id or params.get("analysis_id") != analysis.id:
            raise HTTPException(403, "只能取消自己发起的分析")
    analysis.analysis_status = "cancelled"
    analysis.analysis_phase = "cancelled"
    analysis.error_message = "用户手动取消"
    await db.execute(
        text(
            "DELETE FROM collection_tasks "
            "WHERE task_type = 'failure_analysis' "
            "  AND dedupe_key = :dedupe_key "
            "  AND status = 'pending'"
        ),
        {"dedupe_key": f"failure_analysis:{job_id}"},
    )
    await db.commit()

    logger.info(f"Analysis cancelled for job {job_id}")
    return {"success": True, "message": "分析已取消"}

@router.get("/failure-analysis/list", response_model=FailureAnalysisListResponse)
async def list_failure_analyses(
    request: Request,
    problem_category: str | None = Query(default=None),
    analysis_status_filter: str | None = Query(default=None, alias="analysis_status"),
    workflow_name: str | None = Query(default=None),
    days_back: int | None = Query(default=7),
    job_ids: list[int] | None = Query(default=None, description="按当前页 Job ID 列表精确过滤"),
    page: int | None = Query(default=None, ge=1, description="页码（从 1 开始）"),
    page_size: int | None = Query(default=None, ge=1, le=200, description="每页条数"),
    db: DbSession = None,
):
    from failure_analysis.failure_analysis import FailureAnalysisService
    service = FailureAnalysisService()
    filters: dict[str, Any] = {}
    if problem_category:
        filters["problem_category"] = problem_category
    if analysis_status_filter:
        filters["analysis_status"] = analysis_status_filter
    if workflow_name:
        filters["workflow_name"] = workflow_name
    if job_ids:
        filters["job_ids"] = job_ids
    elif days_back:
        filters["days_back"] = days_back
    if page is not None and page_size is not None:
        filters["page"] = page
        filters["page_size"] = page_size
    result = await service.list_analyses(filters=filters, db=db)
    return {**result, "items": [_analysis_view(request, item) for item in result["items"]]}


@router.get("/failure-analysis/{analysis_id}", response_model=FailureAnalysisResponse)
async def get_failure_analysis(
    analysis_id: int,
    request: Request,
    db: DbSession,
):
    from failure_analysis.failure_analysis import FailureAnalysisService
    service = FailureAnalysisService()
    analysis = await service.get_analysis(analysis_id=analysis_id, db=db)
    if not analysis:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="分析记录不存在")
    return _analysis_view(request, analysis)

@router.get("/jobs/{job_id}/failure-analysis", response_model=FailureAnalysisResponse | None)
async def get_job_failure_analysis(
    job_id: int,
    request: Request,
    db: DbSession,
):
    from failure_analysis.failure_analysis import FailureAnalysisService
    service = FailureAnalysisService()
    analysis = await service.get_analysis_by_job_id(job_id=job_id, db=db)
    if not analysis:
        return None
    return _analysis_view(request, analysis)

# ============ CI Agent Config ============

@router.get("/agent-config")
async def get_failure_analysis_agent_config(
    _: CurrentUser,
    db: DbSession,
):
    """获取 CI 失败分析独立 Agent 配置。"""
    from services.ci_agent_config import get_ci_agent_config

    return await get_ci_agent_config(db)


@router.put("/agent-config")
async def update_failure_analysis_agent_config(
    data: dict,
    _: CurrentAdminUser,
    db: DbSession,
    request: Request,
):
    """更新 CI 失败分析独立 DSH Agent 配置。"""
    from pydantic import ValidationError

    from services.ci_agent_config import (
        CIAgentConfigUpdateRequest,
        get_ci_agent_config,
        save_ci_agent_config,
    )

    try:
        payload = CIAgentConfigUpdateRequest.model_validate(data)
        previous = await get_ci_agent_config(db)
        if "automatic" not in payload.model_fields_set:
            payload.automatic = previous.automatic
        elif payload.automatic != previous.automatic:
            require(request, "ci.config.auto_analysis")
        return await save_ci_agent_config(db, payload)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc.errors()[0].get("msg", "参数校验失败"))) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/agent-config/test")
async def test_failure_analysis_agent_config(
    data: dict,
    _: CurrentAdminUser,
    db: DbSession,
):
    """测试 CI 失败分析独立分析模型连通性（不落库）。"""
    from pydantic import ValidationError

    from services.ci_agent_config import CIAgentConfigUpdateRequest, test_ci_agent_connectivity

    try:
        payload = CIAgentConfigUpdateRequest.model_validate(data)
        return await test_ci_agent_connectivity(db, payload)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc.errors()[0].get("msg", "参数校验失败"))) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


# ============ Public Share API (no auth) ============

@router.post("/failure-analysis/{analysis_id}/share")
async def share_ci_report(analysis_id: int, options: ShareOptions, db: DbSession, actor: CurrentSuperAdminUser):
    return await issue_share(db, actor, "ci", analysis_id, options)


@router.delete("/failure-analysis/{analysis_id}/share")
async def revoke_ci_report(analysis_id: int, db: DbSession, actor: CurrentSuperAdminUser):
    return await revoke_shares(db, actor, "ci", analysis_id)


@router.get("/public/analysis/{share_token}")
async def get_public_analysis(
    share_token: str,
    db: DbSession,
):
    """通过分享链接查看分析报告（无需登录）"""
    from infrastructure.persistence.models import JobFailureAnalysis

    analysis_id, allow_download = await resolve_share(db, "ci", share_token)
    analysis = await db.get(JobFailureAnalysis, analysis_id)
    if not analysis:
        raise HTTPException(status_code=404, detail="分享链接不存在或已过期")
    return {
        "job_id": analysis.job_id, "workflow_name": analysis.workflow_name,
        "analysis_status": analysis.analysis_status, "problem_category": analysis.problem_category,
        "root_cause_summary": analysis.root_cause_summary,
        "improvement_measures_summary": analysis.improvement_measures_summary,
        "has_report": bool(analysis.report_file_path), "allow_download": allow_download,
    }


@router.get("/public/analysis/{share_token}/report")
async def get_public_analysis_report(
    share_token: str,
    db: DbSession,
    download: bool = Query(default=False),
):
    """通过分享链接查看/下载分析报告全文（无需登录）"""
    from infrastructure.persistence.models import JobFailureAnalysis

    analysis_id, _ = await resolve_share(db, "ci", share_token, download=download)
    analysis = await db.get(JobFailureAnalysis, analysis_id)
    if not analysis or not analysis.report_file_path:
        raise HTTPException(status_code=404, detail="报告不存在")
    from infrastructure.storage.failure_analysis_file_store import FailureAnalysisFileStore

    file_store = FailureAnalysisFileStore()
    content = await file_store.read_report_by_path(analysis.report_file_path) or ""
    if download:
        from fastapi.responses import PlainTextResponse
        return PlainTextResponse(content, media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f"attachment; filename=report_{analysis.job_id}.md"})
    return {"content": content}


@router.get("/public/analysis/{share_token}/pdf")
async def download_public_analysis_pdf(
    share_token: str,
    db: DbSession,
):
    """下载分析报告 PDF（无需登录）"""


    from infrastructure.persistence.models import JobFailureAnalysis

    analysis_id, _ = await resolve_share(db, "ci", share_token, download=True)
    analysis = await db.get(JobFailureAnalysis, analysis_id)
    if not analysis:
        raise HTTPException(status_code=404, detail="报告不存在")

    # 优先使用预生成的 PDF 缓存
    if analysis.pdf_file_path:
        from pathlib import Path
        pdf_path = Path("/app/data") / analysis.pdf_file_path
        if pdf_path.exists():
            from fastapi.responses import FileResponse
            return FileResponse(str(pdf_path), media_type="application/pdf",
                filename=f"report_{analysis.job_id}.pdf")

    # 无缓存时现场生成（稍慢但保证可用）
    if not analysis.report_file_path:
        raise HTTPException(status_code=404, detail="报告文件不存在")

    from infrastructure.storage.failure_analysis_file_store import FailureAnalysisFileStore
    file_store = FailureAnalysisFileStore()
    md_content = await file_store.read_report_by_path(analysis.report_file_path) or ""

    from failure_analysis.failure_analysis import FailureAnalysisService
    svc = FailureAnalysisService()
    meta = {
        "category": analysis.problem_category or "-",
        "status": "已完成" if analysis.analysis_status == "completed" else analysis.analysis_status,
        "summary": analysis.root_cause_summary or "-",
        "measures": analysis.improvement_measures_summary or "-",
        "provider": analysis.llm_provider or "",
        "model": analysis.llm_model or "",
        "duration": analysis.generation_time_seconds,
    }
    pdf_path = await svc._generate_pdf(md_content, analysis.workflow_name, "", analysis.job_id, metadata=meta)
    if pdf_path:
        analysis.pdf_file_path = pdf_path
        await db.commit()
        from fastapi.responses import FileResponse
        return FileResponse(pdf_path, media_type="application/pdf",
            filename=f"report_{analysis.job_id}.pdf")

    raise HTTPException(status_code=500, detail="PDF 生成失败")


# ============ Daily Failure Tracking ============

def _daily_failure_query(
    *,
    start_date: str | None,
    end_date: str | None,
    workflow_name: str | None,
    processing_status: str | None,
    notes_search: str | None,
):
    """Build the shared filtered query used by the page and CSV export."""
    deleted_runs_subq = select(CIResult.run_id).where(CIResult.deleted_at.isnot(None))
    stmt = select(DailyFailureRecord).where(
        DailyFailureRecord.deleted_at.is_(None),
        ~DailyFailureRecord.run_id.in_(deleted_runs_subq),
    )
    if start_date:
        try:
            parsed_start_date = datetime.strptime(start_date, "%Y-%m-%d").date()
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="start_date 格式须为 YYYY-MM-DD",
            ) from None
        stmt = stmt.where(DailyFailureRecord.report_date >= parsed_start_date)
    if end_date:
        try:
            parsed_end_date = datetime.strptime(end_date, "%Y-%m-%d").date()
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="end_date 格式须为 YYYY-MM-DD",
            ) from None
        stmt = stmt.where(DailyFailureRecord.report_date <= parsed_end_date)
    if workflow_name:
        stmt = stmt.where(DailyFailureRecord.workflow_name == workflow_name)
    if processing_status:
        stmt = stmt.where(DailyFailureRecord.processing_status == processing_status)
    if notes_search:
        stmt = stmt.where(DailyFailureRecord.notes.like(f"%{notes_search}%"))
    return stmt

async def _resolve_live_daily_failure_metadata(
    db: DbSession,
    records: list[DailyFailureRecord],
) -> tuple[dict[int, str | None], dict[int, str | None]]:
    """Join daily failure records with Nightly cases & model_fo_mappings for live FO and PL."""
    if not records:
        return {}, {}

    from infrastructure.persistence.models import NightlyTestCase
    from services.ci_run_sync import _extract_case_name_from_job
    from tooling.model_fo_mapping import (
        load_model_fo_and_pl_mappings,
        lookup_case_model_fo,
        lookup_case_pl,
    )

    try:
        fo_map, pl_map = await load_model_fo_and_pl_mappings(db)
        nightly_res = await db.execute(
            select(NightlyTestCase.job_name, NightlyTestCase.model_fo, NightlyTestCase.pl)
        )
        nightly_rows = nightly_res.all() if hasattr(nightly_res, "all") else []
    except AttributeError:
        return (
            {rec.id: rec.model_fo for rec in records},
            {rec.id: getattr(rec, "owner_group_pl", None) for rec in records},
        )
    nightly_case_names: set[str] = set()
    nightly_fo_by_case: dict[str, str] = {}
    nightly_pl_by_case: dict[str, str] = {}
    for job_name, model_fo, pl_val in nightly_rows:
        cleaned_name = (job_name or "").strip()
        if not cleaned_name:
            continue
        nightly_case_names.add(cleaned_name)
        cleaned_fo = (model_fo or "").strip()
        if cleaned_fo and cleaned_name not in nightly_fo_by_case:
            nightly_fo_by_case[cleaned_name] = cleaned_fo
        cleaned_pl = (pl_val or "").strip()
        if cleaned_pl and cleaned_name not in nightly_pl_by_case:
            nightly_pl_by_case[cleaned_name] = cleaned_pl

    resolved_fos: dict[int, str | None] = {}
    resolved_pls: dict[int, str | None] = {}
    for rec in records:
        case_name = (
            (rec.display_name or "").strip()
            or (_extract_case_name_from_job(rec.job_name) or "").strip()
        )
        live_fo = (
            lookup_case_model_fo(fo_map, case_name)
            or nightly_fo_by_case.get(case_name)
        )
        if live_fo:
            resolved_fos[rec.id] = live_fo
        elif case_name in nightly_case_names:
            # Case is managed in Nightly cases and currently has no FO assigned.
            resolved_fos[rec.id] = None
        else:
            resolved_fos[rec.id] = rec.model_fo

        live_pl = (
            lookup_case_pl(pl_map, case_name)
            or nightly_pl_by_case.get(case_name)
        )
        if live_pl:
            resolved_pls[rec.id] = live_pl
        elif case_name in nightly_case_names:
            resolved_pls[rec.id] = None
        else:
            resolved_pls[rec.id] = getattr(rec, "owner_group_pl", None)
    return resolved_fos, resolved_pls

def _normalize_daily_failure_branch(raw: str | None) -> str | None:
    return normalize_hyphen_release_branch(raw)


def _resolve_daily_failure_branch(rec: DailyFailureRecord) -> str | None:
    """Resolve branch name strictly from persisted source_branch (normalizing legacy releases-*)."""
    return _normalize_daily_failure_branch(getattr(rec, "source_branch", None))

async def _resolve_run_created_at_map(
    db: AsyncSession,
    records: list[DailyFailureRecord],
) -> dict[int, datetime | None]:
    """Resolve each run_id's immutable first-trigger timestamp (GitHub `created_at`, UTC naive)."""
    run_ids = sorted({int(rec.run_id) for rec in records if getattr(rec, "run_id", None) is not None})
    if not run_ids:
        return {}
    res = await db.execute(
        select(CIResult.run_id, CIResult.data, CIResult.started_at).where(CIResult.run_id.in_(run_ids))
    )
    rows = res.all() if hasattr(res, "all") else []
    out: dict[int, datetime | None] = {}
    for run_id, raw_data, started_at in rows:
        payload = _json_object(raw_data)
        raw_created = payload.get("created_at")
        parsed_created: datetime | None = None
        if isinstance(raw_created, str) and raw_created.strip():
            try:
                dt = datetime.fromisoformat(raw_created.strip().replace("Z", "+00:00"))
                parsed_created = dt.astimezone(UTC).replace(tzinfo=None) if dt.tzinfo is not None else dt
            except ValueError:
                parsed_created = None
        out[int(run_id)] = parsed_created or started_at
    return out


def _serialize_daily_failure_job(
    rec: DailyFailureRecord,
    live_fos: dict[int, str | None],
    live_pls: dict[int, str | None] | None = None,
    run_created_at_map: dict[int, datetime | None] | None = None,
    *,
    run_deleted: bool = False,
) -> DailyFailureJob:
    raw_source_branch = getattr(rec, "source_branch", None)
    resolved_branch = _resolve_daily_failure_branch(rec) or raw_source_branch or "main"
    raw_report_date = getattr(rec, "report_date", None)
    fallback_pl = getattr(rec, "owner_group_pl", None)
    run_created_at = (
        run_created_at_map.get(int(rec.run_id))
        if (run_created_at_map is not None and getattr(rec, "run_id", None) is not None)
        else None
    )
    return DailyFailureJob(
        id=rec.id,
        job_id=rec.job_id or 0,
        run_id=rec.run_id,
        run_created_at=run_created_at,
        report_date=str(raw_report_date) if raw_report_date is not None else None,
        source_branch=resolved_branch,
        workflow_name=rec.workflow_name,
        job_name=rec.job_name,
        conclusion=rec.conclusion,
        started_at=rec.started_at,
        completed_at=rec.completed_at,
        duration_seconds=rec.duration_seconds,
        hardware=rec.hardware,
        owner=rec.owner,
        owner_email=None,
        display_name=rec.display_name,
        test_model=rec.test_model,
        model_fo=live_fos.get(rec.id, rec.model_fo),
        owner_group_pl=live_pls.get(rec.id, fallback_pl) if live_pls is not None else fallback_pl,
        deployment_type=rec.deployment_type,
        processing_time=rec.processing_time,
        closure_time=rec.closure_time,
        processing_status=rec.processing_status or "未处理",
        problem_category=rec.problem_category,
        problem_description=getattr(rec, "problem_description", None),
        is_ci_issue=getattr(rec, "is_ci_issue", None),
        dts_ticket=getattr(rec, "dts_ticket", None),
        introduced_pr=getattr(rec, "introduced_pr", None),
        fixed_pr=getattr(rec, "fixed_pr", None) or rec.related_pr,
        related_pr=rec.related_pr,
        notes=rec.notes,
        updated_by=rec.updated_by,
        status_updated_at=rec.status_updated_at,
        github_job_url=rec.github_job_url,
        deleted_at=getattr(rec, "deleted_at", None),
        deleted_by=getattr(rec, "deleted_by", None),
        run_deleted=run_deleted,
    )


@router.get(
    "/daily-failures/problem-categories",
    response_model=DailyFailureProblemCategoriesResponse,
    summary="获取实际问题分类配置",
)
async def get_daily_failure_problem_categories(db: DbSession):
    """获取每日失败追踪与 AI 分析共享的问题分类标签列表与启用状态。"""
    return await _load_daily_failure_problem_categories(db)


@router.put(
    "/daily-failures/problem-categories",
    response_model=DailyFailureProblemCategoriesResponse,
    summary="更新实际问题分类配置",
)
async def update_daily_failure_problem_categories(
    payload: DailyFailureProblemCategoriesUpdateRequest,
    current_user: CurrentUser,
    db: DbSession,
):
    """保存共享问题分类标签配置；同一 ID 更名时自动同步历史失败记录、AI 分析报告与 Agent 评价。"""
    return await save_daily_failure_problem_categories(
        db,
        raw_items=payload.items,
        updated_by=current_user.username,
    )


_PR_URL_NUMBER_RE = re.compile(r"/pull/(\d+)(?:\b|[/?#])")


def _normalize_optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    trimmed = value.strip()
    return trimmed or None


def _compact_related_pr(value: str | None) -> str | None:
    normalized = _normalize_optional_text(value)
    if normalized is None:
        return None
    if len(normalized) <= 20:
        return normalized
    match = _PR_URL_NUMBER_RE.search(normalized)
    if match:
        return match.group(1)[:20]
    return normalized[:20]


def _apply_daily_failure_update_fields(
    rec: DailyFailureRecord,
    update: DailyFailureUpdateRequest | DailyFailureBatchUpdateRequest,
    update_fields: set[str],
) -> None:
    if "processing_status" in update_fields and update.processing_status is not None:
        rec.processing_status = update.processing_status
    if "owner" in update_fields:
        rec.owner = _normalize_optional_text(update.owner)
    if "problem_category" in update_fields:
        rec.problem_category = _normalize_problem_categories_str(update.problem_category)
    if "problem_description" in update_fields:
        rec.problem_description = _normalize_optional_text(update.problem_description)
    if "is_ci_issue" in update_fields:
        rec.is_ci_issue = update.is_ci_issue
    if "dts_ticket" in update_fields:
        rec.dts_ticket = _normalize_optional_text(update.dts_ticket)
    if "introduced_pr" in update_fields:
        rec.introduced_pr = _normalize_optional_text(update.introduced_pr)
    if "fixed_pr" in update_fields:
        normalized_fixed_pr = _normalize_optional_text(update.fixed_pr)
        rec.fixed_pr = normalized_fixed_pr
        if "related_pr" not in update_fields:
            rec.related_pr = _compact_related_pr(normalized_fixed_pr)
    if "related_pr" in update_fields:
        normalized_related_pr = _normalize_optional_text(update.related_pr)
        rec.related_pr = _compact_related_pr(normalized_related_pr)
        if "fixed_pr" not in update_fields:
            rec.fixed_pr = normalized_related_pr
    if "notes" in update_fields:
        rec.notes = update.notes
    if "processing_time" in update_fields:
        rec.processing_time = update.processing_time
    if "closure_time" in update_fields:
        rec.closure_time = update.closure_time


@router.get("/daily-failures/paginated", response_model=DailyFailurePageResponse)
async def list_daily_failures_paginated(
    db: DbSession,
    start_date: str | None = Query(None, description="开始日期 YYYY-MM-DD（北京时间）"),
    end_date: str | None = Query(None, description="结束日期 YYYY-MM-DD（北京时间）"),
    branches: list[str] | None = Query(None, description="来源分支筛选（可多选）"),
    keyword: str | None = Query(None, description="用例名称 / 备注模糊搜索"),
    run_id: str | None = Query(None, description="Run ID 模糊匹配"),
    hardwares: list[str] | None = Query(None, description="覆盖机型筛选（可多选）"),
    model_fos: list[str] | None = Query(None, description="模型 FO 筛选（可多选）"),
    owners: list[str] | None = Query(None, description="责任人筛选（可多选）"),
    is_ci_issue: str | None = Query(None, description="是否为 CI 问题: yes/no/unset"),
    problem_categories: list[str] | None = Query(None, description="实际问题分类筛选（可多选，支持 __unset__）"),
    page: int = Query(1, ge=1, description="页码（从 1 开始）"),
    page_size: int = Query(30, ge=1, le=200, description="每页条数"),
):
    """数据库侧去重、筛选与真正 LIMIT/OFFSET 分页查询每日失败追踪列表，仅按当前页关联 Nightly 用例模型FO。"""
    from services.ci_run_sync import _extract_case_name_from_job
    from tooling.model_fo_mapping import load_model_fo_mappings, lookup_case_model_fo

    deleted_runs_subq = select(CIResult.run_id).where(CIResult.deleted_at.isnot(None))
    date_conditions: list[Any] = [
        DailyFailureRecord.deleted_at.is_(None),
        ~DailyFailureRecord.run_id.in_(deleted_runs_subq),
    ]
    if start_date:
        try:
            parsed_start_date = datetime.strptime(start_date, "%Y-%m-%d").date()
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="start_date 格式须为 YYYY-MM-DD",
            ) from None
        date_conditions.append(DailyFailureRecord.report_date >= parsed_start_date)
    if end_date:
        try:
            parsed_end_date = datetime.strptime(end_date, "%Y-%m-%d").date()
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="end_date 格式须为 YYYY-MM-DD",
            ) from None
        date_conditions.append(DailyFailureRecord.report_date <= parsed_end_date)

    # 1) 仅按轻量 DISTINCT 元数据生成当前日期范围的下拉筛选项（不加载整表 ORM 行）
    meta_rows = (
        await db.execute(
            select(
                DailyFailureRecord.source_branch,
                DailyFailureRecord.workflow_name,
                DailyFailureRecord.hardware,
                DailyFailureRecord.deployment_type,
                DailyFailureRecord.job_name,
                DailyFailureRecord.display_name,
                DailyFailureRecord.model_fo,
                DailyFailureRecord.owner,
            )
            .where(*date_conditions)
            .distinct()
        )
    ).all()

    fo_map = await load_model_fo_mappings(db)
    nightly_res = await db.execute(select(NightlyTestCase.job_name, NightlyTestCase.model_fo))
    nightly_rows = nightly_res.all() if hasattr(nightly_res, "all") else []
    nightly_case_names: set[str] = set()
    nightly_fo_by_case: dict[str, str] = {}
    for n_job_name, n_model_fo in nightly_rows:
        cleaned_name = (n_job_name or "").strip()
        if not cleaned_name:
            continue
        nightly_case_names.add(cleaned_name)
        cleaned_fo = (n_model_fo or "").strip()
        if cleaned_fo and cleaned_name not in nightly_fo_by_case:
            nightly_fo_by_case[cleaned_name] = cleaned_fo

    branch_options: set[str] = set()
    hardware_options: set[str] = set()
    fo_options: set[str] = set()
    owner_options: set[str] = set()

    branch_set = {b.strip() for b in (branches or []) if b and b.strip()}
    hardware_set = {h.strip() for h in (hardwares or []) if h and h.strip()}
    fo_set = {f.strip() for f in (model_fos or []) if f and f.strip()}
    owner_set = {o.strip() for o in (owners or []) if o and o.strip()}
    run_id_query = (run_id or "").strip()
    kw = (keyword or "").strip().lower()
    ci_issue_filter = (is_ci_issue or "").strip().lower()
    category_set = {c.strip() for c in (problem_categories or []) if c and c.strip()}

    matched_branch_pairs: set[tuple[str, str]] = set()
    matched_hw_tuples: set[tuple[str, str, str, str]] = set()
    matched_fo_tuples: set[tuple[str, str, str]] = set()

    for m_branch, m_wf, m_hw, m_dep, m_job, m_disp, m_fo, m_owner in meta_rows:
        # 仅按持久化的 source_branch 推导分支（兼容历史 releases-v* 规范化为 releases/v*）
        resolved_br = _normalize_daily_failure_branch(m_branch)
        if resolved_br:
            branch_options.add(resolved_br)
        if branch_set and (resolved_br or "") in branch_set:
            matched_branch_pairs.add((m_branch or "", m_job or ""))

        is_560t = bool(
            re.search(r"560t", m_wf or "", re.IGNORECASE)
            or re.search(r"560t", m_hw or "", re.IGNORECASE)
            or re.search(r"560t", m_job or "", re.IGNORECASE)
        )
        hw_base = "A3-560T" if is_560t else (m_hw or "").strip()
        hw_label = ""
        if hw_base:
            low_job = (m_job or "").lower()
            low_dep = (m_dep or "").lower()
            if "multi-node" in low_job or "multi" in low_dep:
                nm = re.search(r",\s*(\d+)\s*\)", m_job or "")
                hw_suffix = f"{nm.group(1)}机" if nm else "多机"
            elif "single-node" in low_job or "single" in low_dep:
                hw_suffix = "单机"
            else:
                hw_suffix = ""
            hw_label = f"{hw_base}{hw_suffix}"
        hw_label = hw_label or (m_hw or "").strip()
        if hw_label:
            hardware_options.add(hw_label)
        if hardware_set and hw_label in hardware_set:
            matched_hw_tuples.add((m_wf or "", m_hw or "", m_dep or "", m_job or ""))

        case_name = (m_disp or "").strip() or (_extract_case_name_from_job(m_job) or "").strip()
        live_fo = lookup_case_model_fo(fo_map, case_name) or nightly_fo_by_case.get(case_name)
        if live_fo:
            eff_fo = live_fo
        elif case_name in nightly_case_names:
            eff_fo = ""
        else:
            eff_fo = (m_fo or "").strip()
        if eff_fo:
            fo_options.add(eff_fo)
        if fo_set and eff_fo in fo_set:
            matched_fo_tuples.add((m_job or "", m_disp or "", m_fo or ""))

        cleaned_owner = (m_owner or "").strip()
        if cleaned_owner:
            owner_options.add(cleaned_owner)

    # 2) 构建纯 SQL 去重 CTE + 筛选条件 + COUNT + LIMIT/OFFSET 分页
    empty_result = (
        (bool(branch_set) and not matched_branch_pairs)
        or (bool(hardware_set) and not matched_hw_tuples)
        or (bool(fo_set) and not matched_fo_tuples)
    )

    page_records: list[DailyFailureRecord] = []
    total = 0
    if not empty_result:
        ranked_cte = (
            select(
                DailyFailureRecord.id.label("id"),
                func.row_number()
                .over(
                    partition_by=(
                        DailyFailureRecord.run_id,
                        DailyFailureRecord.workflow_name,
                        DailyFailureRecord.job_name,
                    ),
                    order_by=(
                        func.coalesce(
                            DailyFailureRecord.completed_at,
                            DailyFailureRecord.started_at,
                        ).desc(),
                        DailyFailureRecord.id.desc(),
                    ),
                )
                .label("rn"),
            )
            .where(*date_conditions)
            .cte("daily_failure_latest_ranked")
        )

        filter_clauses: list[Any] = [ranked_cte.c.rn == 1]

        if branch_set:
            bp_list = sorted(matched_branch_pairs)
            filter_clauses.append(
                or_(
                    *(
                        tuple_(
                            func.coalesce(DailyFailureRecord.source_branch, ""),
                            func.coalesce(DailyFailureRecord.job_name, ""),
                        ).in_(bp_list[i : i + 500])
                        for i in range(0, len(bp_list), 500)
                    )
                )
            )
        if run_id_query:
            filter_clauses.append(
                cast(DailyFailureRecord.run_id, String).contains(run_id_query, autoescape=True)
            )
        if hardware_set:
            hw_list = sorted(matched_hw_tuples)
            filter_clauses.append(
                or_(
                    *(
                        tuple_(
                            func.coalesce(DailyFailureRecord.workflow_name, ""),
                            func.coalesce(DailyFailureRecord.hardware, ""),
                            func.coalesce(DailyFailureRecord.deployment_type, ""),
                            func.coalesce(DailyFailureRecord.job_name, ""),
                        ).in_(hw_list[i : i + 500])
                        for i in range(0, len(hw_list), 500)
                    )
                )
            )
        if fo_set:
            fo_list = sorted(matched_fo_tuples)
            filter_clauses.append(
                or_(
                    *(
                        tuple_(
                            func.coalesce(DailyFailureRecord.job_name, ""),
                            func.coalesce(DailyFailureRecord.display_name, ""),
                            func.coalesce(DailyFailureRecord.model_fo, ""),
                        ).in_(fo_list[i : i + 500])
                        for i in range(0, len(fo_list), 500)
                    )
                )
            )
        if owner_set:
            filter_clauses.append(DailyFailureRecord.owner.in_(sorted(owner_set)))
        if ci_issue_filter == "yes":
            filter_clauses.append(DailyFailureRecord.is_ci_issue.is_(True))
        elif ci_issue_filter == "no":
            filter_clauses.append(DailyFailureRecord.is_ci_issue.is_(False))
        elif ci_issue_filter == "unset":
            filter_clauses.append(DailyFailureRecord.is_ci_issue.is_(None))
        if category_set:
            cat_clauses: list[Any] = []
            for cat in sorted(category_set):
                if cat == "__unset__":
                    cat_clauses.append(
                        or_(
                            DailyFailureRecord.problem_category.is_(None),
                            func.trim(DailyFailureRecord.problem_category) == "",
                        )
                    )
                else:
                    cat_clauses.append(
                        or_(
                            DailyFailureRecord.problem_category == cat,
                            DailyFailureRecord.problem_category.like(f"{cat},%"),
                            DailyFailureRecord.problem_category.like(f"%,{cat}"),
                            DailyFailureRecord.problem_category.like(f"%,{cat},%"),
                            DailyFailureRecord.problem_category.like(f"{cat}，%"),
                            DailyFailureRecord.problem_category.like(f"%，{cat}"),
                            DailyFailureRecord.problem_category.like(f"%，{cat}，%"),
                        )
                    )
            filter_clauses.append(or_(*cat_clauses))
        if kw:
            filter_clauses.append(
                or_(
                    func.lower(func.coalesce(DailyFailureRecord.job_name, "")).contains(
                        kw, autoescape=True
                    ),
                    func.lower(func.coalesce(DailyFailureRecord.display_name, "")).contains(
                        kw, autoescape=True
                    ),
                    func.lower(func.coalesce(DailyFailureRecord.test_model, "")).contains(
                        kw, autoescape=True
                    ),
                    func.lower(func.coalesce(DailyFailureRecord.notes, "")).contains(
                        kw, autoescape=True
                    ),
                    func.lower(func.coalesce(DailyFailureRecord.problem_description, "")).contains(
                        kw, autoescape=True
                    ),
                    func.lower(func.coalesce(DailyFailureRecord.dts_ticket, "")).contains(
                        kw, autoescape=True
                    ),
                    func.lower(func.coalesce(DailyFailureRecord.introduced_pr, "")).contains(
                        kw, autoescape=True
                    ),
                    func.lower(func.coalesce(DailyFailureRecord.fixed_pr, "")).contains(
                        kw, autoescape=True
                    ),
                    func.lower(func.coalesce(DailyFailureRecord.owner_group_pl, "")).contains(
                        kw, autoescape=True
                    ),
                )
            )

        total = int(
            (
                await db.execute(
                    select(func.count(DailyFailureRecord.id))
                    .join(ranked_cte, DailyFailureRecord.id == ranked_cte.c.id)
                    .where(*filter_clauses)
                )
            ).scalar_one()
            or 0
        )

        offset = (page - 1) * page_size
        page_records = list(
            (
                await db.execute(
                    select(DailyFailureRecord)
                    .join(ranked_cte, DailyFailureRecord.id == ranked_cte.c.id)
                    .where(*filter_clauses)
                    .order_by(
                        DailyFailureRecord.report_date.desc(),
                        DailyFailureRecord.source_branch.asc(),
                        DailyFailureRecord.run_id.desc(),
                        DailyFailureRecord.job_name.asc(),
                        DailyFailureRecord.id.desc(),
                    )
                    .offset(offset)
                    .limit(page_size)
                )
            ).scalars().all()
        )

    live_fos, live_pls = await _resolve_live_daily_failure_metadata(db, page_records)
    run_created_at_map = await _resolve_run_created_at_map(db, page_records)

    return DailyFailurePageResponse(
        items=[
            _serialize_daily_failure_job(rec, live_fos, live_pls, run_created_at_map)
            for rec in page_records
        ],
        total=total,
        page=page,
        page_size=page_size,
        filter_options=DailyFailureFilterOptions(
            branches=sorted(branch_options),
            hardwares=sorted(hardware_options),
            model_fos=sorted(fo_options),
            owners=sorted(owner_options),
        ),
    )


@router.get("/daily-failures", response_model=list[DailyFailureListResponse])
async def list_daily_failures(
    db: DbSession,
    start_date: str | None = Query(None, description="开始日期 YYYY-MM-DD（北京时间），不传则查全部"),
    end_date: str | None = Query(None, description="结束日期 YYYY-MM-DD（北京时间），不传则查全部"),
    workflow_name: str | None = Query(None, description="按 workflow 名称筛选"),
    processing_status: str | None = Query(None, description="按处理状态筛选: 未处理/处理中/已修复/已关闭"),
    notes_search: str | None = Query(None, description="按备注文本模糊搜索"),
):
    """查询每日失败记录（从物化表 daily_failure_records 直查，并实时关联 Nightly 用例模型FO）"""
    stmt = _daily_failure_query(
        start_date=start_date,
        end_date=end_date,
        workflow_name=workflow_name,
        processing_status=processing_status,
        notes_search=notes_search,
    ).order_by(
        DailyFailureRecord.report_date.desc(),
        DailyFailureRecord.workflow_name.asc(),
        DailyFailureRecord.run_id.desc(),
        DailyFailureRecord.job_name.asc(),
        DailyFailureRecord.id.desc(),
    )
    if not start_date and not end_date:
        stmt = stmt.limit(10000)

    result = await db.execute(stmt)
    records = list(result.scalars().all())
    live_fos, live_pls = await _resolve_live_daily_failure_metadata(db, records)
    run_created_at_map = await _resolve_run_created_at_map(db, records)

    # 按日期分组
    grouped: dict[str, list[DailyFailureJob]] = {}
    for rec in records:
        date_str = str(rec.report_date)
        grouped.setdefault(date_str, []).append(
            _serialize_daily_failure_job(rec, live_fos, live_pls, run_created_at_map)
        )

    response: list[DailyFailureListResponse] = []
    for date_str in sorted(grouped.keys(), reverse=True):
        jobs = grouped[date_str]
        response.append(DailyFailureListResponse(
            date=date_str,
            stats=DailyFailureStats(
                date=date_str,
                total_failed_jobs=len(jobs),
                cancelled=sum(1 for j in jobs if j.conclusion == "cancelled"),
                unprocessed=sum(1 for j in jobs if j.processing_status == "未处理"),
                processing=sum(1 for j in jobs if j.processing_status == "处理中"),
                fixed=sum(1 for j in jobs if j.processing_status == "已修复"),
                closed=sum(1 for j in jobs if j.processing_status == "已关闭"),
            ),
            jobs=jobs,
        ))

    return response

def _require_failure_assignment(request: Request, current_user: CurrentUser) -> None:
    if current_user.role not in ("admin", "super_admin"):
        raise HTTPException(403, "只有运维管理员可以转派责任人")
    require(request, "ci.failure.assign")


@router.put("/daily-failures/{record_id}/status", response_model=DailyFailureJob)
async def update_failure_status(
    record_id: int,
    update: DailyFailureUpdateRequest,
    request: Request,
    current_user: CurrentUser,
    db: DbSession,
):
    """单条更新处理信息。非本人负责的记录需额外授权，转派权限独立校验。"""
    stmt = (
        select(DailyFailureRecord)
        .where(
            DailyFailureRecord.id == record_id,
            DailyFailureRecord.deleted_at.is_(None),
        )
        .with_for_update()
    )
    result = await db.execute(stmt)
    rec = result.scalar_one_or_none()

    if not rec:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="记录不存在")

    if current_user.role not in ("admin", "super_admin") and (
        not rec.owner or rec.owner != current_user.username
    ):
        require(request, "ci.failure.update_all")

    update_fields = update.model_fields_set
    if "owner" in update_fields:
        _require_failure_assignment(request, current_user)
    if not update_fields:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="至少提供一个需要更新的字段",
        )

    _apply_daily_failure_update_fields(rec, update, update_fields)
    rec.updated_by = current_user.username
    rec.status_updated_at = datetime.now(UTC)
    await db.commit()
    await db.refresh(rec)

    live_fos, live_pls = await _resolve_live_daily_failure_metadata(db, [rec])
    run_created_at_map = await _resolve_run_created_at_map(db, [rec])
    return _serialize_daily_failure_job(rec, live_fos, live_pls, run_created_at_map)


@router.put("/daily-failures/batch-status")
async def batch_update_failure_status(
    update: DailyFailureBatchUpdateRequest,
    request: Request,
    current_user: CurrentUser,
    db: DbSession,
    ids: list[int] = Query(..., description="要更新的每日失败记录 ID"),
):
    """批量更新失败记录中明确提交的字段。"""
    if not ids:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="ids 不能为空")
    if len(ids) > 200:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="单次最多 200 条")
    update_fields = update.model_fields_set
    if not update_fields:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="至少选择一个更新字段")

    if "owner" in update_fields:
        _require_failure_assignment(request, current_user)
    stmt = (
        select(DailyFailureRecord)
        .where(
            DailyFailureRecord.id.in_(ids),
            DailyFailureRecord.deleted_at.is_(None),
        )
        .with_for_update()
    )
    result = await db.execute(stmt)
    records = result.scalars().all()

    if len(records) != len(ids):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="部分记录不存在")

    if current_user.role not in ("admin", "super_admin") and any(
        not rec.owner or rec.owner != current_user.username for rec in records
    ):
        raise HTTPException(403, "包含无权处理的记录，未执行批量更新")
    now = datetime.now(UTC)
    for rec in records:
        _apply_daily_failure_update_fields(rec, update, update_fields)
        rec.updated_by = current_user.username
        rec.status_updated_at = now

    await db.commit()
    return {"message": f"已更新 {len(records)} 条记录", "count": len(records)}


class DailyFailureDeleteRequest(BaseModel):
    ids: list[int] = Field(..., min_length=1, max_length=200)


@router.post("/daily-failures/delete")
async def delete_daily_failure_records(
    payload: DailyFailureDeleteRequest,
    db: DbSession,
    current_user: CurrentAdminUser,
):
    """批量标记删除指定的每日失败追踪记录（软删除，不参与列表与综合报告统计，需管理员）。"""
    unique_ids = sorted({int(rid) for rid in payload.ids if rid and int(rid) > 0})
    if not unique_ids:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="ids 不能为空")
    now = datetime.now(UTC).replace(tzinfo=None)
    actor = getattr(current_user, "username", None)
    res = await db.execute(
        update(DailyFailureRecord)
        .where(
            DailyFailureRecord.id.in_(unique_ids),
            DailyFailureRecord.deleted_at.is_(None),
        )
        .values(deleted_at=now, deleted_by=actor)
        .execution_options(synchronize_session="fetch")
    )
    await db.commit()
    deleted = int(getattr(res, "rowcount", 0) or 0)
    return {"deleted": deleted, "message": f"已标记删除 {deleted} 条记录"}


@router.get("/daily-failures/deleted", response_model=DailyFailureDeletedPageResponse)
async def list_deleted_daily_failure_records(
    db: DbSession,
    _: CurrentAdminUser,
    keyword: str | None = Query(None, description="按用例名称 / Run ID / 分支 / 删除人筛选"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
):
    """查询已标记删除的每日失败追踪记录（回收站，仅管理员可见）。"""
    conditions: list[Any] = [DailyFailureRecord.deleted_at.isnot(None)]
    kw = (keyword or "").strip().lower()
    if kw:
        conditions.append(
            or_(
                cast(DailyFailureRecord.run_id, String).contains(kw, autoescape=True),
                func.lower(func.coalesce(DailyFailureRecord.job_name, "")).contains(kw, autoescape=True),
                func.lower(func.coalesce(DailyFailureRecord.display_name, "")).contains(kw, autoescape=True),
                func.lower(func.coalesce(DailyFailureRecord.source_branch, "")).contains(kw, autoescape=True),
                func.lower(func.coalesce(DailyFailureRecord.workflow_name, "")).contains(kw, autoescape=True),
                func.lower(func.coalesce(DailyFailureRecord.deleted_by, "")).contains(kw, autoescape=True),
            )
        )

    total = int(
        (
            await db.execute(select(func.count(DailyFailureRecord.id)).where(*conditions))
        ).scalar_one()
        or 0
    )
    offset = (page - 1) * page_size
    rows = list(
        (
            await db.execute(
                select(DailyFailureRecord)
                .where(*conditions)
                .order_by(DailyFailureRecord.deleted_at.desc(), DailyFailureRecord.id.desc())
                .offset(offset)
                .limit(page_size)
            )
        ).scalars().all()
    )
    live_fos, live_pls = await _resolve_live_daily_failure_metadata(db, rows)
    run_created_at_map = await _resolve_run_created_at_map(db, rows)
    page_run_ids = sorted({int(r.run_id) for r in rows if r.run_id})
    deleted_parent_run_ids: set[int] = set()
    if page_run_ids:
        del_parent_rows = (
            await db.execute(
                select(CIResult.run_id).where(
                    CIResult.run_id.in_(page_run_ids),
                    CIResult.deleted_at.isnot(None),
                )
            )
        ).scalars().all()
        deleted_parent_run_ids = {int(rid) for rid in del_parent_rows if rid is not None}

    return DailyFailureDeletedPageResponse(
        items=[
            _serialize_daily_failure_job(
                rec,
                live_fos,
                live_pls,
                run_created_at_map,
                run_deleted=int(rec.run_id) in deleted_parent_run_ids,
            )
            for rec in rows
        ],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.post("/daily-failures/restore")
async def restore_daily_failure_records(
    payload: DailyFailureRestoreRequest,
    db: DbSession,
    _: CurrentAdminUser,
):
    """恢复已标记删除的每日失败追踪记录（所属 Workflow Run 仍处于已删除状态的记录会跳过并提示）。"""
    unique_ids = sorted({int(rid) for rid in payload.ids if rid and int(rid) > 0})
    if not unique_ids:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="ids 不能为空")

    records = list(
        (
            await db.execute(
                select(DailyFailureRecord).where(
                    DailyFailureRecord.id.in_(unique_ids),
                    DailyFailureRecord.deleted_at.isnot(None),
                )
            )
        ).scalars().all()
    )
    if not records:
        return {"restored": 0, "skipped_deleted_run": 0, "message": "没有可恢复的已删除记录"}

    run_ids = sorted({int(r.run_id) for r in records if r.run_id})
    deleted_parent_run_ids: set[int] = set()
    if run_ids:
        del_parent_rows = (
            await db.execute(
                select(CIResult.run_id).where(
                    CIResult.run_id.in_(run_ids),
                    CIResult.deleted_at.isnot(None),
                )
            )
        ).scalars().all()
        deleted_parent_run_ids = {int(rid) for rid in del_parent_rows if rid is not None}

    restored = 0
    skipped_deleted_run = 0
    for rec in records:
        if int(rec.run_id) in deleted_parent_run_ids:
            skipped_deleted_run += 1
            continue
        rec.deleted_at = None
        rec.deleted_by = None
        restored += 1

    await db.commit()
    if skipped_deleted_run > 0 and restored > 0:
        msg = f"已恢复 {restored} 条记录（另有 {skipped_deleted_run} 条所属 Workflow 已删除，请先在 Workflow 状态回收站恢复对应 Run）"
    elif skipped_deleted_run > 0:
        msg = f"所选 {skipped_deleted_run} 条记录的所属 Workflow 仍处于已删除状态，请先在 Workflow 状态回收站恢复对应 Run"
    else:
        msg = f"已恢复 {restored} 条记录"
    return {
        "restored": restored,
        "skipped_deleted_run": skipped_deleted_run,
        "message": msg,
    }


# ============ Nightly Gantt ============

_NIGHTLY_GANTT_CACHE: dict[tuple[int, str], tuple[float, dict]] = {}
_NIGHTLY_GANTT_CACHE_TTL = 600  # 10 分钟，降低 GitHub API 配额消耗


@router.get("/nightly-gantt/{run_number}", response_model=NightlyGanttResponse)
async def get_nightly_gantt(
    run_number: int,
    db: DbSession,
    hardware: str = Query("a3", description="硬件类型：a2 或 a3，默认 a3"),
):
    """获取 nightly 测试用例执行甘特图数据

    按 run_number 定位 workflow run（优先查数据库 CIResult，未命中回退 GitHub API 翻页），
    拉取该 run 的全部 jobs，过滤基础设施 Job 并按 Multi-node/Double-node/Single-node 分类，
    返回北京时间起止时间、耗时、状态等结构化数据，供前端渲染甘特图。

    数据来源：GitHub Actions API（vllm-project/vllm-ascend 仓库的 nightly workflow）。
    结果按 (run_number, hardware) 缓存 10 分钟，降低 GitHub API 配额消耗。
    """
    from infrastructure.clients.github_client import GitHubClient
    from nightly_gantt.nightly_gantt_service import NightlyGanttService

    cache_key = (run_number, hardware)
    now_ts = datetime.now(UTC).timestamp()
    cached = _NIGHTLY_GANTT_CACHE.get(cache_key)
    if cached is not None and (now_ts - cached[0]) < _NIGHTLY_GANTT_CACHE_TTL:
        return cached[1]

    if not global_github_configured():
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="GITHUB_TOKEN not configured",
        )

    client = GitHubClient(
        owner=settings.GITHUB_OWNER,
        repo=settings.GITHUB_REPO,
    )
    svc = NightlyGanttService(db=db, github_client=client)
    try:
        data = await svc.get_gantt_data(run_number=run_number, hardware=hardware)
        _NIGHTLY_GANTT_CACHE[cache_key] = (now_ts, data)
        return data
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from None
    except RuntimeError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from None
    except Exception as e:
        logger.error(f"Failed to build nightly gantt for run #{run_number}: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to build nightly gantt: {str(e)}",
        ) from None
    finally:
        await client.close()


# ============ Nightly Test Case CRUD ============

@router.get("/nightly-config-cases")
async def list_nightly_config_cases(
    db: DbSession,
    _: CurrentUser,
    branch: str = Query("", description="分支名，默认首个匹配分支"),
    coverage: str = Query("", description="按覆盖机型筛选"),
    keyword: str = Query("", description="按用例名称 / 配置 / FO 搜索"),
    page: int = Query(1, ge=1, description="页码"),
    page_size: int = Query(20, ge=1, le=200, description="每页条数"),
):
    """直接从数据库 nightly_test_cases 分页并按条件筛选查询最新 Nightly 用例表。"""
    from services.ci_nightly_config import get_nightly_config_cases

    return await get_nightly_config_cases(
        db,
        branch=branch,
        coverage=coverage,
        keyword=keyword,
        page=page,
        page_size=page_size,
    )


@router.post("/nightly-config-cases/sync")
async def sync_nightly_config_cases_endpoint(
    db: DbSession,
    _: CurrentUser,
    branch: str = Query("main", description="分支名，默认 main"),
):
    """从 GitHub 同步指定分支的 nightly_config.yaml 入库并返回最新用例表。"""
    from services.ci_nightly_config import sync_nightly_config_cases

    return await sync_nightly_config_cases(db, branch=branch)


@router.put("/nightly-config-cases/model-fo")
async def update_nightly_config_case_model_fo(
    payload: NightlyConfigModelFoUpdateRequest,
    db: DbSession,
    _: CurrentUser,
):
    """更新 Nightly 用例的模型 FO，持久化到映射表与当日快照。"""
    from services.ci_nightly_config import update_nightly_case_model_fo

    return await update_nightly_case_model_fo(
        db,
        name=payload.name,
        model_path=payload.model_path,
        section=payload.section,
        branch=payload.branch,
        model_fo=payload.model_fo,
    )


@router.put("/nightly-config-cases/pl")
async def update_nightly_config_case_pl(
    payload: NightlyConfigPlUpdateRequest,
    db: DbSession,
    _: CurrentUser,
):
    """更新 Nightly 用例的 PL，持久化到映射表并同步到每日失败追踪。"""
    from services.ci_nightly_config import update_nightly_case_pl

    return await update_nightly_case_pl(
        db,
        name=payload.name,
        model_path=payload.model_path,
        section=payload.section,
        branch=payload.branch,
        pl=payload.pl,
    )


@router.get("/nightly-config-cases/export")
async def export_nightly_config_cases_endpoint(
    db: DbSession,
    _: CurrentUser,
    branch: str = Query("", description="分支名，默认首个匹配分支"),
    coverage: str = Query("", description="按覆盖机型筛选"),
    keyword: str = Query("", description="按用例名称 / 配置 / FO / PL 搜索"),
):
    """按当前筛选条件导出全部 Nightly 用例为 Excel（.xlsx），可直接编辑模型FO/PL后回导。"""
    from services.ci_nightly_config import export_nightly_config_cases_xlsx

    content, filename, row_count = await export_nightly_config_cases_xlsx(
        db,
        branch=branch,
        coverage=coverage,
        keyword=keyword,
    )
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Export-Row-Count": str(row_count),
        },
    )


@router.post("/nightly-config-cases/import")
async def import_nightly_config_cases_endpoint(
    db: DbSession,
    _: CurrentUser,
    file: UploadFile = File(..., description="与导出格式一致的 .xlsx 或 .csv 文件"),
):
    """导入与导出格式一致的 Nightly 用例文件，批量同步更新模型FO与PL。"""
    from services.ci_nightly_config import import_nightly_config_cases_file

    content = await file.read()
    if not content:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="上传文件为空")
    if len(content) > 5 * 1024 * 1024:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="文件大小不能超过 5MB")
    try:
        return await import_nightly_config_cases_file(
            db,
            content=content,
            filename=file.filename or "",
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

# ============ CI Agent 评价（与 Daily 流水线完全解耦）============


@router.get("/agent-evaluation/analyses")
async def get_ci_agent_evaluations(
    db: DbSession,
    _user: CurrentUser,
    page: int = Query(1, ge=1, description="页码（从 1 开始）"),
    page_size: int = Query(20, ge=1, le=100, description="每页条数"),
    start_date: date | None = Query(None, description="开始日期 YYYY-MM-DD（北京时间）"),
    end_date: date | None = Query(None, description="结束日期 YYYY-MM-DD（北京时间）"),
    keyword: str = Query("", max_length=255, description="用例名称 / Workflow / Run ID 模糊搜索"),
    category: str | None = Query(None, description="按问题分类筛选"),
    rating_status: Literal["all", "rated", "unrated", "garbage"] = Query(
        "all", description="按评价状态筛选: all / rated / unrated / garbage"
    ),
):
    """服务端分页查询已完成 CI 失败分析及其人工评价与准确率统计。"""
    from services.ci_agent_evaluation import list_ci_evaluations

    try:
        return await list_ci_evaluations(
            db,
            page=page,
            page_size=page_size,
            start_date=start_date,
            end_date=end_date,
            keyword=keyword,
            category=category,
            rating_status=rating_status,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc


@router.put("/agent-evaluation/analyses/{eval_id}")
async def update_ci_agent_evaluation(
    eval_id: int,
    body: dict[str, Any],
    db: DbSession,
    user: CurrentAdminUser,
):
    """保存或清空单条 CI Agent 评价记录（仅管理员/超级管理员可操作）。"""
    from pydantic import ValidationError

    from services.ci_agent_evaluation import (
        CIEvaluationConflict,
        CIEvaluationInput,
        save_ci_evaluation,
    )

    try:
        parsed = CIEvaluationInput.model_validate(body)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=exc.errors(),
        ) from exc

    try:
        return await save_ci_evaluation(
            db,
            eval_id=eval_id,
            body=parsed,
            reviewer=user.username,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except CIEvaluationConflict as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc


@router.delete("/agent-evaluation/analyses")
async def delete_ci_agent_evaluations_batch(
    db: DbSession,
    _user: CurrentAdminUser,
    ids: list[int] = Query(..., description="要删除的评价记录 ID 列表"),
):
    """删除选中的 CI Agent 评价记录（仅删除评价表记录，不影响每日失败追踪报告）。"""
    from services.ci_agent_evaluation import delete_ci_evaluations

    if not ids:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="ids 不能为空")
    if len(ids) > 200:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="单次最多删除 200 条")
    deleted = await delete_ci_evaluations(db, ids=ids)
    return {"deleted": deleted, "message": f"已删除 {deleted} 条评价记录"}


@router.delete("/agent-evaluation/analyses/{eval_id}")
async def delete_ci_agent_evaluation_one(
    eval_id: int,
    db: DbSession,
    _user: CurrentAdminUser,
):
    """删除单条 CI Agent 评价记录。"""
    from services.ci_agent_evaluation import delete_ci_evaluations

    deleted = await delete_ci_evaluations(db, ids=[eval_id])
    if deleted == 0:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="评价记录不存在")
    return {"deleted": deleted, "message": "已删除评价记录"}
