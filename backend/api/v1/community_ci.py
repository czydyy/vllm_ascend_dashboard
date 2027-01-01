"""Community CI projections. No sync-on-read, raw payloads, logs or operator metadata."""

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import JSON, case, false, func, select, type_coerce

from api.deps import CurrentUser, DbSession
from api.v1.ci import _workflow_branch_cards, _workflow_status_page
from api.v1.daily_pipeline import CaseService
from contracts.schemas import (
    WorkflowStatusBranchCardsResponse,
    WorkflowStatusPageResponse,
    WorkflowStatusRun,
)
from infrastructure.persistence.models import (
    CIResult,
    DailyPipelineConfig,
)
from reporting.ci_daily_report_builder import CIDailyReportBuilder, ReportRequest, parse_window
from services.ci_nightly_config import get_nightly_config_cases
from services.ci_workflow_watch import get_watch_config

router = APIRouter()
_PUBLIC_REPO = "vllm-project/vllm-ascend"


# The collector stores a GitHub run in a TEXT column. Query only specific JSON
# scalars; invalid or missing provenance must not fall back to the current repo.
_payload = type_coerce(case((func.json_valid(CIResult.data), CIResult.data), else_="{}"), JSON)


def _workflow_scope():
    # Apply the same repository/visibility checks to every page and aggregation.
    # Do not truncate before the common date, category and branch filters.
    return (
        _payload["repository", "full_name"].as_string() == _PUBLIC_REPO,
        # MySQL's as_boolean() treats missing keys as false. Require explicit JSON false.
        func.json_extract(_payload, "$.repository.private") == false(),
    )


def _public_runs(*columns):
    return select(
        CIResult.workflow_name,
        CIResult.branch,
        CIResult.event,
        CIResult.status,
        CIResult.conclusion,
        CIResult.started_at,
        _payload["dashboard_evidence", "renamed_branch"].as_string().label("alias"),
        _payload["name"].as_string().label("run_name"),
        _payload["pull_requests", 0, "number"].as_integer().label("pr"),
        *columns,
    ).where(CIResult.deleted_at.is_(None), *_workflow_scope())


def _public_run(run: WorkflowStatusRun) -> WorkflowStatusRun:
    # Rebuild instead of forwarding internal metadata or repository settings.
    repo = f"https://github.com/{_PUBLIC_REPO}"
    return WorkflowStatusRun(
        run_id=run.run_id, workflow_name=run.workflow_name, display_name=run.workflow_name,
        branch=run.branch, category=run.category, pr_number=run.pr_number,
        status=run.status, conclusion=run.conclusion, hardware=run.hardware,
        duration_seconds=run.duration_seconds, created_at=run.created_at, cases=run.cases,
        html_url=f"{repo}/actions/runs/{run.run_id}",
        pr_url=f"{repo}/pull/{run.pr_number}" if run.pr_number else None,
    )


@router.get("/ci-workflows/list", response_model=WorkflowStatusPageResponse, response_model_exclude_unset=True)
async def workflow_page(
    db: DbSession, _: CurrentUser, start_time: datetime | None = None, end_time: datetime | None = None,
    categories: str | None = None, branch: str | None = None, hardware: str | None = None,
    include_cases: bool = True, page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=5000),
):
    result = await _workflow_status_page(
        db, start_time, end_time, categories, hardware, branch, False, include_cases, page, page_size,
        scope=_workflow_scope(),
    )
    result.items = [_public_run(run) for run in result.items]
    return result


@router.get("/ci-workflows/branch-cards", response_model=WorkflowStatusBranchCardsResponse,
            response_model_exclude_unset=True)
async def workflow_cards(
    db: DbSession, _: CurrentUser, start_time: datetime | None = None, end_time: datetime | None = None,
    branch: str | None = None, max_runs_per_workflow: int = Query(20, ge=1, le=50),
):
    result = await _workflow_branch_cards(
        db, start_time, end_time, branch, max_runs_per_workflow, scope=_workflow_scope(),
    )
    for card in result.cards:
        for workflow in card.workflows:
            workflow.rule_display_name = None
            workflow.latest_run = _public_run(workflow.latest_run)
            workflow.runs = [_public_run(run) for run in workflow.runs]
    return result


@router.get("/ci-nightly/list")
async def nightly_page(
    db: DbSession, _: CurrentUser, branch: str = "", coverage: str = "", keyword: str = "",
    page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=200),
):
    if (await get_watch_config(db)).defaultRepository != _PUBLIC_REPO:
        return {"items": [], "total": 0, "branch": "", "branches": [], "coverage_options": []}
    result = await get_nightly_config_cases(
        db, branch=branch, coverage=coverage, keyword=keyword, page=page, page_size=page_size, public_only=True,
    )
    return {
        **{key: result[key] for key in ("branch", "branches", "coverage_options", "page", "page_size", "total", "synced_at")},
        "items": [
            {key: row.get(key) for key in ("name", "hardware", "section", "size", "run_on_recipe")} | {"key": str(index)}
            for index, row in enumerate(result["items"])
        ],
    }


@router.get("/daily-cases/list")
async def daily_page(
    db: DbSession, _: CurrentUser, service: CaseService, name: str | None = None,
    hardware: Annotated[list[str] | None, Query()] = None, test_type: Annotated[list[str] | None, Query()] = None,
    status: Annotated[list[str] | None, Query()] = None, tags: Annotated[list[str] | None, Query()] = None,
    page: int = Query(1, ge=1), page_size: int = Query(10, ge=1, le=200),
):
    repo = await db.execute(select(DailyPipelineConfig.config_value).where(DailyPipelineConfig.config_key == "repository"))
    if repo.scalar_one_or_none() != _PUBLIC_REPO:
        return {"items": [], "total": 0, "filterOptions": {"hardware": [], "testType": [], "status": [], "tags": []}}
    result = await service.list_cases_paginated(
        is_daily=True, name=name, hardware=hardware, test_type=test_type, tags=tags, status=status,
        page=page, page_size=page_size,
    )
    fields = ("id", "name", "branch", "hardware", "testType", "tags", "status", "successCount", "failureCount", "isAgentRecommended")
    return {
        **{key: result[key] for key in ("total", "page", "pageSize")},
        "filterOptions": {key: result["filterOptions"][key] for key in ("hardware", "testType", "tags", "status")},
        "items": [{key: row.get(key) for key in fields} | {"executionTimes": []} for row in result["items"]],
    }


def _report_totals(report: dict[str, Any]) -> dict[str, Any]:
    # Only standard chart data. Raw failure rows, FO names, log excerpts, AI
    # evaluations and links never leave the service for a summary-only viewer.
    summary = report["summary"]
    fields = (
        "total_runs", "passed_runs", "failed_runs", "running_runs", "skipped_runs", "other_runs",
        "success_rate", "workflow_by_category", "total_failed", "failure_by_category", "ci_issue_distribution",
        "processing_distribution", "analysis_distribution", "unprocessed_failures", "processing_failures",
        "closed_failures", "cancelled_failures", "closure_rate", "ai_analyzed_count", "ai_coverage_rate",
        "top_failure_category", "top_failure_category_count", "avg_duration_seconds", "p90_duration_seconds",
        "max_duration_seconds", "case_total", "case_executed", "case_pass_rate",
    )
    totals = {k: summary[k] for k in fields if k in summary}
    totals["case_ranking"] = [
        {key: item.get(key) for key in ("name", "count", "category", "hardware")}
        for item in summary.get("case_ranking", [])
    ]
    for key in ("hardware_breakdown", "branch_breakdown"):
        totals[key] = [
            {k: row.get(k) for k in ("name", "total", "ci_issue", "non_ci", "unset")}
            for row in summary.get(key, [])
        ]
    return {
        "summary": totals,
        "case_stats": {key: report["case_stats"].get(key) for key in (
            "total", "executed", "passed", "failed", "skipped", "running", "tracked_runs", "pass_rate",
        )},
        "trends": [{k: row.get(k) for k in (
            "date", "label", "total", "passed", "failed", "success_rate", "case_pass_rate", "failure_total",
            "failure_ci_issue", "failure_non_ci", "failure_unset", "category_counts", "non_ci_category_counts",
        )} for row in report.get("trends", [])],
        "filter_options": {k: report["filter_options"][k] for k in ("hardwares", "branches")},
    }


@router.get("/ci-report/summary")
async def report_summary(
    db: DbSession, _: CurrentUser, start: str | None = None, end: str | None = None, all_time: bool = False,
    hardware: str | None = None, branch: str | None = None,
):
    try:
        start_utc, end_utc = parse_window(start, end)
    except ValueError as exc:
        raise HTTPException(400, "无效日期范围") from exc
    report = await CIDailyReportBuilder(db, run_scope=_workflow_scope()).build_report(ReportRequest(
        start_utc=start_utc, end_utc=end_utc, all_time=all_time, hardware=hardware, branch=branch,
    ))
    return _report_totals(report)
