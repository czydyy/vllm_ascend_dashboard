"""Read PR metrics and review activity from a small, fictional SQLite dataset."""

import os
import secrets
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Session

os.environ.setdefault("JWT_SECRET", secrets.token_hex(32))

from infrastructure.persistence.models import PullRequest
from pr_pipeline.pr_pipeline_service import PRPipelineService

START = datetime(2026, 3, 4, 16, tzinfo=UTC)
DAY = date(2026, 3, 5)


@pytest.fixture
def pipeline():
    engine = create_engine("sqlite://")
    PullRequest.__table__.create(engine)
    with Session(engine) as session:
        def add(number, *, branch="main", created=START, author="writer", state="open", **fields):
            session.add(PullRequest(
                owner="demo", repo="sample", pr_number=number, title=f"Change {number}",
                base_branch=branch, author=author, state=state, created_at=created, **fields,
            ))

        db = SimpleNamespace(execute=AsyncMock(side_effect=session.execute))
        yield PRPipelineService(["main"], start_date=DAY, end_date=DAY), db, add
    engine.dispose()


@pytest.mark.asyncio
async def test_metrics_share_samples_and_fetch_only_ten_display_rows(pipeline):
    service, db, add = pipeline
    for i in reversed(range(12)):
        add(i + 1, state="merged", merged_at=START + timedelta(days=i))
    add(
        13, first_review_at=START + timedelta(hours=1), first_approved_at=START + timedelta(hours=4),
        ci_started_at=START, ci_completed_at=START + timedelta(minutes=30),
    )
    add(14, state="closed", first_review_at=START + timedelta(hours=5), ci_started_at=START)
    add(15, branch="release", state="merged", merged_at=START + timedelta(days=80))
    add(16, created=START + timedelta(days=1), state="merged", merged_at=START + timedelta(days=60))
    metrics = await service.get_metrics(db, "demo", "sample")

    assert db.execute.await_count == 3
    queries = [call.args[0] for call in db.execute.await_args_list]
    titles = [q for q in queries if "title" in q.selected_columns]
    assert len(titles) == 1
    assert any(isinstance(v, list) and len(v) == 10 for v in titles[0].compile().params.values())
    assert all("data" not in q.selected_columns for q in queries)
    assert metrics.first_response_hours.avg == 3
    assert metrics.review_to_approval_hours.avg == 3
    assert (metrics.ci_duration_hours.count, metrics.ci_duration_hours.avg) == (1, 0.5)
    cycle = metrics.total_cycle_hours
    assert (cycle.count, cycle.avg, cycle.p50, cycle.p90) == (12, 132, 132, 240)
    assert cycle == metrics.merge_hours
    assert [p["pr_number"] for p in metrics.slowest_prs] == list(range(12, 2, -1))
    assert metrics.slowest_prs[0]["hours"] == 264
    assert len(metrics.survival_distribution) == 31
    assert metrics.survival_distribution[0]["count"] == 1
    assert metrics.survival_distribution[1]["count"] == 2
    assert metrics.survival_distribution[11]["cumulative_percent"] == 100
    overview = await service.get_overview(db, "demo", "sample")
    assert overview.avg_time_to_merge_hours == cycle.avg
    assert overview.avg_time_to_first_review_hours == metrics.first_response_hours.avg


@pytest.mark.asyncio
async def test_no_merged_samples_skip_display_query(pipeline):
    service, db, add = pipeline
    add(1, state="closed", merged_at=START + timedelta(hours=5))
    add(2, state="merged", merged_at=None)
    metrics = await service.get_metrics(db, "demo", "sample")
    assert db.execute.await_count == 2
    assert metrics.total_cycle_hours.count == 0
    assert metrics.total_cycle_hours.p50 is None
    assert metrics.total_cycle_hours.p90 is None
    assert metrics.survival_distribution == metrics.slowest_prs == []
    overview = await service.get_overview(db, "demo", "sample")
    assert overview.avg_time_to_merge_hours is metrics.total_cycle_hours.avg is None


@pytest.mark.asyncio
async def test_reversed_timestamps_do_not_skew_metrics_or_hide_real_zeroes(pipeline):
    service, db, add = pipeline
    hour = timedelta(hours=1)
    add(
        1, state="merged", merged_at=START - hour, first_review_at=START - hour,
        ci_started_at=START + 3 * hour, ci_completed_at=START,
    )
    add(
        2, state="merged", merged_at=START, first_review_at=START, first_approved_at=START,
        ci_started_at=START, ci_completed_at=START,
    )
    add(3, first_review_at=START + 2 * hour, first_approved_at=START + hour)
    metrics = await service.get_metrics(db, "demo", "sample")
    overview = await service.get_overview(db, "demo", "sample")
    assert metrics.first_response_hours.count == 2
    assert metrics.first_response_hours.avg == overview.avg_time_to_first_review_hours == 1
    for metric in (metrics.review_to_approval_hours, metrics.ci_duration_hours, metrics.total_cycle_hours):
        assert (metric.count, metric.avg, metric.p50, metric.p90) == (1, 0, 0, 0)
    assert overview.avg_time_to_merge_hours == 0
    assert metrics.survival_distribution[0]["count"] == 1
    assert [pr["pr_number"] for pr in metrics.slowest_prs] == [2]


@pytest.mark.asyncio
async def test_authors_sorted_by_merged_count_then_name_across_pages(pipeline):
    service, db, add = pipeline
    add(1, author="alpha", state="merged", merged_at=START)
    add(2, author="alpha")
    add(3, author="alpha")
    for number, author in enumerate(["zeta", "zeta", "beta", "beta"], start=4):
        add(number, author=author, state="merged", merged_at=START)
    expected = [("beta", 2, 2), ("zeta", 2, 2), ("alpha", 3, 1)]
    for index, row in enumerate(expected):
        page = await service.get_contributors(
            db, "demo", "sample", type="author", sort_by="merged_count", skip=index, limit=1,
        )
        assert page.total == len(expected)
        assert [(r.username, r.pr_count, r.merged_count) for r in page.items] == [row]


@pytest.mark.asyncio
async def test_author_open_count_matches_drill_down_without_loading_commit_data(pipeline):
    service, db, add = pipeline
    add(1, author="first", state="closed")
    add(2, author="first", state="merged", merged_at=START)
    add(3, author="second", is_draft=True)
    add(4, author="second", author_email="second@example.invalid")
    add(5, author="second", branch="other")
    page = await service.get_contributors(
        db, "demo", "sample", type="author", sort_by="open_count", include_emails=False,
    )
    assert db.execute.await_count == 2
    assert [(row.username, row.open_count) for row in page.items] == [("second", 2), ("first", 0)]
    assert all(not row.emails and row.primary_email is None for row in page.items)
    service._get_npu_stats = AsyncMock(return_value={})
    opened = await service.get_list(db, "demo", "sample", author="second", state="open")
    assert opened.total == page.items[0].open_count


def review(identifier, login, timestamp, state="COMMENTED"):
    return {"id": identifier, "user": {"login": login}, "state": state, "submitted_at": timestamp}


@pytest.mark.asyncio
async def test_each_reviewer_has_one_first_response_per_pr_and_separate_review_count(pipeline):
    service, db, add = pipeline
    add(1, first_review_at=START, reviewers=[{"login": "alpha"}], data={"reviews": [
        review(1, "alpha", "2026-03-05T10:00:00+08:00", "APPROVED"),
        review(2, "alpha", "2026-03-05T00:00:00Z"),
        review(2, "alpha", "2026-03-05T00:00:00Z"),
        review(3, "beta", "2026-03-05T04:00:00Z"),
        review(4, "beta", "2026-03-04T17:00:00Z", "PENDING"),
        review(5, "writer", "2026-03-04T17:00:00Z"),
        review(6, "checks[bot]", "2026-03-04T17:00:00Z"),
        review(7, "app", "2026-03-04T17:00:00Z"),
        None,
    ]})
    add(2, data={"reviews": [review(8, "alpha", "2026-03-04T18:00:00")]})
    add(3, first_review_at=START, reviewers=[{"login": "legacy", "state": "APPROVED"}])
    add(4, data={"reviews": [review(9, "legacy", "bad-time"), review(10, "legacy", "2026-03-01T00:00:00Z")]})
    add(5, branch="release", data={"reviews": [review(11, "other", "2026-03-05T02:00:00Z")]})
    add(6, created=START - timedelta(seconds=1), data={"reviews": [review(12, "other", START.isoformat())]})
    response = await service.get_contributors(db, "demo", "sample", type="reviewer")

    assert db.execute.await_count == 2
    query = db.execute.await_args_list[0].args[0]
    assert "JSON_EXTRACT" in str(query.compile(dialect=mysql.dialect()))
    assert "data" not in query.selected_columns
    assert response.total == 3
    assert [(r.username, r.review_count, r.avg_first_response_hours) for r in response.items] == [
        ("alpha", 3, 5.0), ("legacy", 3, None), ("beta", 1, 12.0),
    ]


@pytest.mark.asyncio
async def test_reviewer_filter_precedes_pagination_and_zero_precedes_unknown(pipeline, monkeypatch):
    service, db, add = pipeline
    monkeypatch.setattr(
        "pr_pipeline.pr_pipeline_service.detect_company",
        lambda email: "华为" if email == "member@example.invalid" else None,
    )
    add(1, data={"reviews": [
        review(1, "late", "2026-03-04T17:00:00Z"),
        review(2, "instant", START.isoformat()),
        review(3, "unknown", None),
        review(4, "member", START.isoformat()),
    ]})
    add(2, author="member", author_email="member@example.invalid")
    add(3, branch="other", author="instant", author_email="member@example.invalid")
    add(4, created=START - timedelta(seconds=1), author="late", author_email="member@example.invalid")
    for n, expected in enumerate(["instant", "late", "unknown"]):
        page = await service.get_contributors(
            db, "demo", "sample", type="reviewer", company="none", sort_by="avg_first_response_hours",
            skip=n, limit=1,
        )
        assert page.total == 3
        assert [r.username for r in page.items] == [expected]
    marked = await service.get_contributors(db, "demo", "sample", type="reviewer", company="华为")
    assert marked.total == 1
    assert (marked.items[0].username, marked.items[0].avg_first_response_hours) == ("member", 0.0)
