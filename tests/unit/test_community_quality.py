"""Community quality projections must not expose the full admin views."""

import os
from datetime import date, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

os.environ.setdefault("JWT_SECRET", "local-iam-test-signing-secret-not-for-live-use")

from api.v1.community_quality import (
    list_code_health,
    list_model_results,
    list_suite_snapshots,
    list_upstream_summaries,
    model_list,
)
from infrastructure.persistence.models import (
    CodeMetricsSnapshot,
    ModelConfig,
    ModelReport,
    UpstreamTestSnapshot,
)
from infrastructure.persistence.models import (
    TestSuiteSnapshot as SuiteSnapshot,
)

pytestmark = pytest.mark.asyncio


@pytest.fixture
def quality_db():
    engine = create_engine("sqlite:///:memory:")
    try:
        with engine.begin() as conn:
            for model in (SuiteSnapshot, ModelConfig, ModelReport, UpstreamTestSnapshot, CodeMetricsSnapshot):
                model.__table__.create(conn)
        with Session(engine) as session:
            db = AsyncMock()
            db.execute = AsyncMock(side_effect=session.execute)
            yield session, db
    finally:
        engine.dispose()


@pytest.mark.parametrize("handler", [list_suite_snapshots, list_model_results, list_upstream_summaries, list_code_health])
async def test_empty_views_only_query_existing_data(handler, quality_db):
    _, db = quality_db
    assert await handler(db, None) == []
    db.execute.assert_awaited_once()
    assert db.execute.await_args.args[0].is_select
    db.commit.assert_not_called()


async def test_tests_are_recent_bounded_suite_summaries(quality_db):
    session, db = quality_db
    session.add_all([
        SuiteSnapshot(
            snapshot_date="2026-01-01", suite_name=f"UT-{i}", test_type="ut",
            hardware="A3", card_count=2, total_cases=100, passed_cases=90, failed_cases=7,
            skipped_cases=3, flaky_cases=1, pass_rate=0.90, health_score=95,
            failure_by_category={"internal details": 7},
        )
        for i in range(201)
    ])
    rows = await list_suite_snapshots(db, None)
    assert len(rows) == 200
    assert rows[0].model_dump() == {
        "snapshot_date": "2026-01-01", "suite_name": "UT-200", "test_type": "ut",
        "hardware": "A3", "card_count": 2, "total_cases": 100, "passed_cases": 90, "failed_cases": 7,
        "skipped_cases": 3, "flaky_cases": 1, "pass_rate": 0.9, "health_score": 95,
    }


async def test_models_only_expose_latest_active_metrics(quality_db):
    session, db = quality_db
    now = datetime(2026, 1, 1)
    session.add_all([
        ModelConfig(id=1, model_name="A", series="Qwen", config_yaml="/private", startup_commands="internal"),
        ModelConfig(id=2, model_name="B"),
        ModelConfig(id=3, model_name="C"),
        ModelConfig(id=4, model_name="D", status="inactive"),
        ModelReport(id=1, model_config_id=1, created_at=now, pass_fail="fail", report_json={}),
        ModelReport(
            id=2, model_config_id=1, created_at=now, pass_fail="pass", workflow_run_id=1,
            metrics_json='{"accuracy":0,"avg_throughput":"32","ttft":"NaN"}',
            report_json={"serve_cmd": "private", "metrics": {"accuracy": 1}}, environment={"internal": True},
        ),
        ModelReport(
            id=3, model_config_id=2, created_at=now - timedelta(hours=1), pass_fail="fail",
            report_json={"metrics": {"eval.accuracy": 0.9, "ttft": 42, "a.throughput": 1, "b.throughput": 2}},
        ),
    ])
    first, second, missing = await list_model_results(db, None)
    assert first.model_dump() == {
        "model_name": "A", "series": "Qwen", "created_at": now, "status": "success",
        "accuracy": 0, "throughput": 32, "first_token_latency": None,
    }
    assert (second.model_name, second.status, second.accuracy) == ("B", "failure", 0.9)
    assert (second.first_token_latency, second.throughput) == (42, None)
    assert missing.model_name == "C" and missing.created_at is None and missing.status is None

    rows = await model_list(db, None)
    assert [row["model_name"] for row in rows] == ["A", "B", "C", "D"]
    assert rows[0]["result"] == first
    assert await model_list(db, None, status="inactive") == [rows[3]]
    assert all(set(row) == {"id", "model_name", "series", "status", "result", "updated_at", "has_document"} for row in rows)
    assert "private" not in str(rows) and "internal" not in str(rows)


async def test_upstream_scopes_only_include_counts_from_successful_official_snapshots(quality_db):
    session, db = quality_db
    now = datetime(2026, 1, 1)
    session.add_all([
        UpstreamTestSnapshot(
            id=1, fetched_at=now, weekly_summary={"total": 10, "passed": 8, "failed": 2, "notes": "private"},
            version_summary={"total": 3, "failed": "private", "skipped": False}, version_name="v1",
            weekly_file="/private", weekly_failure_reasons=[{"reason": "private"}],
        ),
        UpstreamTestSnapshot(id=2, status="failed", weekly_summary={"total": 30}),
        UpstreamTestSnapshot(id=3, source_repo="other/repo", weekly_summary={"total": 40}),
        UpstreamTestSnapshot(id=4, version_summary=["invalid"]),
    ])
    weekly, version = await list_upstream_summaries(db, None)
    assert weekly.model_dump() == {
        "scope": "weekly", "version_name": None, "fetched_at": now,
        "total": 10, "passed": 8, "failed": 2, "skipped": None, "unknown": None,
    }
    assert (version.scope, version.version_name, version.total) == ("version", "v1", 3)
    assert version.failed is None and version.skipped is None


async def test_code_health_only_includes_complete_project_totals(quality_db):
    session, db = quality_db
    today = date(2026, 1, 1)
    session.add_all([
        CodeMetricsSnapshot(
            snapshot_date=today, total_loc=12, total_files=3, total_functions=4, cc_per_method=1.5,
            dup_ratio=2.3, health_score=88.5, module_loc={"/private": 12},
        ),
        CodeMetricsSnapshot(snapshot_date=today, repo="other/repo"),
        CodeMetricsSnapshot(snapshot_date=today, branch="work", collection_status="partial"),
    ])
    (row,) = await list_code_health(db, None)
    assert row.model_dump() == {
        "snapshot_date": today, "branch": "main", "total_loc": 12, "total_files": 3,
        "total_functions": 4, "cc_per_method": 1.5, "dup_ratio": 2.3, "health_score": 88.5,
    }
