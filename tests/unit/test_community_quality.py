"""Community quality projections must not expose the full admin views."""

import os
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

os.environ.setdefault("JWT_SECRET", "local-iam-test-signing-secret-not-for-live-use")

from api.v1.community_quality import model_list
from infrastructure.persistence.models import (
    ModelConfig,
    ModelReport,
)

pytestmark = pytest.mark.asyncio


@pytest.fixture
def quality_db():
    engine = create_engine("sqlite:///:memory:")
    try:
        with engine.begin() as conn:
            for model in (ModelConfig, ModelReport):
                model.__table__.create(conn)
        with Session(engine) as session:
            db = AsyncMock()
            db.execute = AsyncMock(side_effect=session.execute)
            yield session, db
    finally:
        engine.dispose()


async def test_empty_model_list_only_queries_existing_data(quality_db):
    _, db = quality_db
    assert await model_list(db, None) == []
    db.execute.assert_awaited_once()
    assert db.execute.await_args.args[0].is_select
    db.commit.assert_not_called()


async def test_models_only_expose_latest_metrics(quality_db):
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

    rows = await model_list(db, None)
    assert [row["model_name"] for row in rows] == ["A", "B", "C", "D"]
    first, second, missing = rows[0]["result"], rows[1]["result"], rows[2]["result"]
    assert first.model_dump() == {
        "model_name": "A", "series": "Qwen", "created_at": now, "status": "success",
        "accuracy": 0, "throughput": 32, "first_token_latency": None,
    }
    assert (second.model_name, second.status, second.accuracy) == ("B", "failure", 0.9)
    assert (second.first_token_latency, second.throughput) == (42, None)
    assert missing.model_name == "C" and missing.created_at is None and missing.status is None
    assert await model_list(db, None, status="inactive") == [rows[3]]
    assert all(set(row) == {"id", "model_name", "series", "status", "result", "updated_at", "has_document"} for row in rows)
    assert "private" not in str(rows) and "internal" not in str(rows)
