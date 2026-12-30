"""Community quality views: stored summaries only, without raw reports or syncs."""

from datetime import date, datetime
from typing import Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel
from sqlalchemy import select

from api.deps import CurrentUser, DbSession
from api.v1.code_metrics import _metrics_overview, _metrics_trends, get_derived_metrics
from api.v1.models import _metric_number, _metrics_object
from contracts.schemas.test_board import TestOverviewResponse, TestSuiteResponse
from infrastructure.persistence.models import (
    CodeMetricsSnapshot,
    ModelConfig,
    ModelReport,
    TestSuiteSnapshot,
    UpstreamTestSnapshot,
)
from test_board.test_board_service import TestBoardService
from upstream_test.service import UpstreamTestService

router = APIRouter()


class SuiteRow(BaseModel):
    snapshot_date: str
    suite_name: str
    test_type: str
    hardware: str | None
    card_count: int | None
    total_cases: int | None
    passed_cases: int | None
    failed_cases: int | None
    skipped_cases: int | None
    flaky_cases: int | None
    pass_rate: float | None
    health_score: float | None


class ModelRow(BaseModel):
    model_name: str
    series: str | None
    status: Literal["success", "failure", "running"] | None
    accuracy: float | None
    throughput: float | None
    first_token_latency: float | None
    created_at: datetime | None


class UpstreamRow(BaseModel):
    fetched_at: datetime
    scope: Literal["weekly", "version"]
    version_name: str | None
    total: int | None
    passed: int | None
    failed: int | None
    skipped: int | None
    unknown: int | None


class CodeHealthRow(BaseModel):
    snapshot_date: date
    branch: str
    total_loc: int | None
    total_files: int | None
    total_functions: int | None
    cc_per_method: float | None
    dup_ratio: float | None
    health_score: float | None


@router.get("/tests", response_model=list[SuiteRow])
async def list_suite_snapshots(db: DbSession, _: CurrentUser):
    suite = TestSuiteSnapshot
    stmt = (
        select(
            suite.snapshot_date, suite.suite_name, suite.test_type, suite.hardware,
            suite.card_count, suite.total_cases, suite.passed_cases, suite.failed_cases,
            suite.skipped_cases, suite.flaky_cases, suite.pass_rate, suite.health_score,
        )
        .order_by(suite.snapshot_date.desc(), suite.id.desc())
        .limit(200)
    )
    return [SuiteRow.model_validate(row) for row in (await db.execute(stmt)).mappings()]


@router.get("/models", response_model=list[ModelRow])
async def list_model_results(db: DbSession, _: CurrentUser):
    return [row["result"] for row in await _model_rows(db, active_only=True)]


@router.get("/models/list")
async def model_list(
    db: DbSession, _: CurrentUser, search: str | None = None, series: str | None = None, status: str | None = None,
):
    return await _model_rows(db, active_only=False, search=search, series=series, status=status)


async def _model_rows(
    db: DbSession, *, active_only: bool, search: str | None = None, series: str | None = None, status: str | None = None,
):
    latest_id = (
        select(ModelReport.id)
        .where(ModelReport.model_config_id == ModelConfig.id)
        .order_by(ModelReport.created_at.desc(), ModelReport.id.desc())
        .limit(1)
        .correlate(ModelConfig)
        .scalar_subquery()
    )
    stmt = (
        select(
            ModelConfig.id, ModelConfig.model_name, ModelConfig.series, ModelConfig.status, ModelReport.created_at,
            ModelConfig.updated_at, ModelConfig.official_doc_url,
            ModelReport.pass_fail, ModelReport.metrics_json,
            ModelReport.report_json["metrics"].label("fallback_metrics"),
        )
        .select_from(ModelConfig)
        .outerjoin(ModelReport, ModelReport.id == latest_id)
    )
    if active_only:  # Keep the original snapshot endpoint stable for older clients.
        stmt = stmt.where(ModelConfig.status == "active").order_by(ModelReport.created_at.desc(), ModelConfig.id).limit(200)
    else:
        if search:
            stmt = stmt.where(ModelConfig.model_name.contains(search))
        if series:
            stmt = stmt.where(ModelConfig.series == series)
        if status:
            stmt = stmt.where(ModelConfig.status == status)
        stmt = stmt.order_by(ModelConfig.id)
    results = []
    for row in await db.execute(stmt):
        metrics = _metrics_object(row.metrics_json) or _metrics_object(row.fallback_metrics)
        result = ModelRow(
            model_name=row.model_name,
            series=row.series,
            status={"pass": "success", "fail": "failure", "running": "running"}.get(row.pass_fail),
            accuracy=_metric_number(metrics, "accuracy", "avg_accuracy", "overall_accuracy"),
            throughput=_metric_number(metrics, "throughput", "avg_throughput", "overall_throughput"),
            first_token_latency=_metric_number(metrics, "first_token_latency", "avg_first_token_latency", "ttft"),
            created_at=row.created_at,
        )
        results.append({
            "id": row.id, "model_name": row.model_name, "series": row.series, "status": row.status,
            "result": result, "updated_at": row.updated_at, "has_document": bool(row.official_doc_url),
        })
    return results


@router.get("/upstream-tests", response_model=list[UpstreamRow])
async def list_upstream_summaries(db: DbSession, _: CurrentUser):
    snapshot = UpstreamTestSnapshot
    stmt = (
        select(snapshot.fetched_at, snapshot.version_name, snapshot.weekly_summary, snapshot.version_summary)
        .where(snapshot.source_repo == "vllm-ascend/upstream-test", snapshot.status == "success")
        .order_by(snapshot.fetched_at.desc(), snapshot.id.desc())
        .limit(30)
    )
    results = []
    for row in await db.execute(stmt):
        for scope, summary in (("weekly", row.weekly_summary), ("version", row.version_summary)):
            if not isinstance(summary, dict) or not summary:
                continue
            counts = {}
            for key in ("total", "passed", "failed", "skipped", "unknown"):
                value = summary.get(key)
                counts[key] = value if type(value) is int and value >= 0 else None
            results.append(UpstreamRow(
                fetched_at=row.fetched_at,
                scope=scope,
                version_name=row.version_name if scope == "version" else None,
                **counts,
            ))
    return results


@router.get("/code-health", response_model=list[CodeHealthRow])
async def list_code_health(db: DbSession, _: CurrentUser):
    snapshot = CodeMetricsSnapshot
    stmt = (
        select(
            snapshot.snapshot_date, snapshot.branch, snapshot.total_loc, snapshot.total_files,
            snapshot.total_functions, snapshot.cc_per_method, snapshot.dup_ratio, snapshot.health_score,
        )
        .where(
            snapshot.repo.in_(("vllm-ascend", "vllm-project/vllm-ascend")),
            snapshot.collection_status == "complete",
        )
        .order_by(snapshot.snapshot_date.desc(), snapshot.id.desc())
        .limit(90)
    )
    return [CodeHealthRow.model_validate(row) for row in (await db.execute(stmt)).mappings()]


@router.get("/tests/overview", response_model=TestOverviewResponse)
async def test_overview(db: DbSession, _: CurrentUser, days: int = Query(7, ge=1, le=90)):
    return await TestBoardService(db).get_overview(days=days)


@router.get("/tests/suites", response_model=list[TestSuiteResponse])
async def test_suites(db: DbSession, _: CurrentUser):
    return await TestBoardService(db).get_suites()


@router.get("/upstream-tests/overview")
async def upstream_overview(db: DbSession, _: CurrentUser):
    overview = await UpstreamTestService(db).get_overview()
    if not overview.get("available") or overview.get("source_repo") != "vllm-ascend/upstream-test":
        return {"available": False, "message": "暂无公开测试结果"}

    def counts(values, *keys):
        return {k: v for k in keys if type(v := (values or {}).get(k)) is int and v >= 0}

    def summary(key):
        return counts(overview[key]["summary"], "total", "passed", "failed", "skipped", "unknown")

    upstream = overview["upstream_tests"]
    return {
        "available": True, "fetched_at": overview["fetched_at"], "stale": overview["stale"],
        "weekly": {"summary": summary("weekly"), **counts(overview["weekly"], "issue_count")},
        "version": {
            "name": overview["version"]["name"], "previous_name": overview["version"]["previous_name"],
            "summary": summary("version"),
        },
        "issues": {
            "summary": counts(overview["issues"]["summary"], "open", "resolved", "other"),
            **counts(overview["issues"], "added_count"),
        },
        "upstream_tests": {"available": upstream.get("available") is True, **counts(upstream, "count")},
    }


def _metrics_scope():
    return (
        CodeMetricsSnapshot.repo.in_(("vllm-ascend", "vllm-project/vllm-ascend")),
        CodeMetricsSnapshot.collection_status == "complete",
    )


@router.get("/code-health/overview")
async def metrics_overview(db: DbSession, _: CurrentUser):
    result = await _metrics_overview(db, *_metrics_scope())
    return {key: result[key] for key in (
        "has_data", "snapshot_date", "collection_status", "health_score", "health_scores", "metrics", "language_loc",
    ) if key in result}


@router.get("/code-health/trends")
async def metrics_trends(db: DbSession, _: CurrentUser, days: int = Query(30, ge=1, le=365)):
    return await _metrics_trends(db, days, *_metrics_scope())


@router.get("/code-health/derived-metrics")
async def metrics_pr_stats(user: CurrentUser, db: DbSession, days: int = Query(30, ge=1, le=365)):
    result = await get_derived_metrics(user, db, days)
    return {key: result[key] for key in (
        "pr_count", "total_additions", "total_deletions", "size_distribution", "type_distribution",
    )}
