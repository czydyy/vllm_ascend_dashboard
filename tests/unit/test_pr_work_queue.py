"""Exercise work-queue reasons and PR event drill-downs against real SQLite SQL."""

import os
import secrets
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine, null
from sqlalchemy.orm import Session

os.environ.setdefault("JWT_SECRET", secrets.token_hex(32))

from infrastructure.persistence.models import PullRequest, ResourceNpuMetrics
from pr_pipeline.pr_pipeline_service import PRPipelineService
from pr_pipeline.work_queue import get_work_queue

DAY = date(2026, 3, 5)
START = datetime(2026, 3, 4, 16, tzinfo=UTC)  # Beijing midnight.
END = START + timedelta(days=1)
SECOND = timedelta(seconds=1)
OLD = START - timedelta(days=450)


@pytest.fixture
def pipeline():
    engine = create_engine("sqlite://")
    PullRequest.__table__.create(engine)
    ResourceNpuMetrics.__table__.create(engine)
    with Session(engine) as session:
        def add(number, *, owner="demo", repo="sample", branch="main", created=START, state="open", **fields):
            session.add(PullRequest(
                owner=owner, repo=repo, pr_number=number, title=f"Update {number}", author="writer",
                base_branch=branch, created_at=created, state=state, **fields,
            ))

        yield SimpleNamespace(execute=AsyncMock(side_effect=session.execute)), add
    engine.dispose()


@pytest.mark.asyncio
async def test_pr_list_search_by_number_and_title_keeps_payloads_in_detail(pipeline):
    db, add = pipeline
    add(12, data={"body": "raw"}, reviewers=[{"login": "reviewer"}])
    add(120)
    add(123, branch="elsewhere")
    service = PRPipelineService(["main"])
    for search in ("12", "#12"):
        page = await service.get_list(db, "demo", "sample", search=search)
        assert [pr.pr_number for pr in page.items] == [12]
        assert page.items[0].data is None and not page.items[0].reviewers
    for call in db.execute.await_args_list:
        statement = str(call.args[0])
        assert all(f"pull_requests.{name}" not in statement for name in ("data", "author_email", "reviewers", "author_avatar_base64"))
    assert (await service.get_list(db, "demo", "sample", search="update 12")).total == 2
    assert (await service.get_list(db, "demo", "sample", search="%")).total == 0
    detail = await service.get_pr_detail(db, "demo", "sample", 12)
    assert detail is not None and detail.data == {"body": "raw"}


@pytest.mark.asyncio
async def test_queue_counts_each_pr_once_and_reads_only_work_item_fields(pipeline):
    db, add = pipeline
    add(3, ci_status="failure", review_status="changes_requested")
    add(2, ci_status="pending", review_status="reviewing")
    add(10, created=OLD, ci_status="failure", review_status=None, data={"body": "sample text"})
    add(4, ci_status="success", review_status="approved", is_draft=True)
    add(5, state="closed", ci_status="failure")
    add(6, state="merged", ci_status="success", review_status="approved")
    add(7, branch="release/2", ci_status="success", review_status="approved")
    add(10, owner="other", ci_status="failure")
    add(10, repo="other", ci_status="failure")

    targets = [" main ", "main", ""]
    result = await get_work_queue(db, "demo", "sample", targets, page_size=2)
    assert db.execute.await_count == 2
    for call in db.execute.await_args_list:
        sql = str(call.args[0])
        for column in ("data", "author_avatar_base64", "author_email", "reviewers", "labels"):
            assert f"pull_requests.{column}" not in sql
    assert (result.open_count, result.draft_count, result.total, result.matched) == (4, 1, 3, 3)
    assert result.counts == {
        "changes": 1, "ci_failed": 2, "first_review": 1, "reviewing": 1,
        "ci_running": 1, "ci_unknown": 0, "verify": 0,
    }
    assert [row.pr_number for row in result.items] == [10, 2]
    assert set(result.items[0].reasons) == {"ci_failed", "first_review"}
    assert set(result.items[1].reasons) == {"ci_running", "reviewing"}
    assert set(result.items[0].model_dump()) == {
        "pr_number", "title", "base_branch", "author", "created_at", "reasons",
    }
    next_page = await get_work_queue(db, "demo", "sample", targets, page=2, page_size=2)
    assert [row.pr_number for row in next_page.items] == [3]
    assert next_page.counts == result.counts
    cross_branch = await get_work_queue(db, "demo", "sample", ["main", "release/2"])
    assert cross_branch.total == 4
    assert cross_branch.counts["verify"] == 1


@pytest.mark.asyncio
async def test_reason_filter_keeps_other_causes_and_avoids_empty_page_queries(pipeline):
    db, add = pipeline
    add(1, created=OLD, review_status="changes_requested", ci_status="timed_out")
    add(2, review_status="approved", ci_status="action_required")
    add(3, review_status="approved", ci_status="queued")
    page = await get_work_queue(db, "demo", "sample", reason="ci_failed", page_size=1)
    assert (page.total, page.matched, page.counts["ci_running"]) == (3, 2, 1)
    assert [row.pr_number for row in page.items] == [1]
    assert set(page.items[0].reasons) == {"changes", "ci_failed"}
    db.execute.reset_mock()
    beyond = await get_work_queue(db, "demo", "sample", reason="ci_failed", page=3, page_size=1)
    assert beyond.counts == page.counts
    assert beyond.items == []
    assert db.execute.await_count == 1
    db.execute.reset_mock()
    empty = await get_work_queue(db, "demo", "sample", ["missing"])
    assert empty.open_count == empty.total == empty.matched == 0
    assert not any(empty.counts.values())
    assert empty.items == []
    assert db.execute.await_count == 1


@pytest.mark.asyncio
async def test_only_explicit_approval_and_ci_success_warrant_verification(pipeline):
    db, add = pipeline
    add(1, ci_status=None, review_status=None)
    add(2, ci_status="success", review_status=None, first_review_at=START)
    add(3, ci_status="cancelled", review_status="approved")
    add(4, ci_status="success", review_status="approved")
    add(5, ci_status="success", review_status="changes_requested")
    add(6, ci_status="success", review_status="approved", is_draft=null())
    result = await get_work_queue(db, "demo", "sample")
    # Legacy NULL is neither a confirmed draft nor confirmed non-draft.
    assert (result.open_count, result.draft_count, result.total) == (6, 0, 5)
    assert {row.pr_number: set(row.reasons) for row in result.items} == {
        1: {"ci_unknown", "first_review"},
        2: {"reviewing"},
        3: {"ci_unknown"},
        4: {"verify"},
        5: {"changes"},
    }
    verify = await get_work_queue(db, "demo", "sample", reason="verify")
    assert verify.matched == result.counts["verify"] == 1
    assert [row.pr_number for row in verify.items] == [4]
    service = PRPipelineService(all_time=True)
    all_open = await service.get_list(db, "demo", "sample", state="open")
    assert all_open.total == result.open_count
    assert next(pr.is_draft for pr in all_open.items if pr.pr_number == 6) is None
    confirmed = await service.get_list(db, "demo", "sample", state="open", is_draft=False)
    assert {pr.pr_number for pr in confirmed.items} == {row.pr_number for row in result.items}


@pytest.mark.asyncio
async def test_beijing_activity_and_drill_down_use_each_events_own_date(pipeline):
    db, add = pipeline
    add(1, created=OLD, state="merged", merged_at=START, closed_at=START)
    add(2, created=OLD, state="closed", closed_at=END - SECOND)
    add(3, created=START)
    add(4, created=END - SECOND, state="merged", merged_at=END, closed_at=END)
    add(5, created=START + SECOND, state="closed", closed_at=END - SECOND)
    add(6, created=OLD, state="merged", merged_at=END - SECOND, closed_at=END - SECOND)
    add(7, created=START - SECOND, state="closed", closed_at=START - SECOND)
    add(8, created=END)
    add(9, created=START, is_draft=True)
    add(10, created=OLD, state="closed", closed_at=END)
    add(11, created=OLD, state="open", closed_at=START)  # Reopened.
    add(12, created=OLD, state="merged", closed_at=START, merged_at=None)
    add(13, branch="release/2", state="merged", merged_at=START, closed_at=START)
    add(1, repo="other", state="closed", closed_at=START)
    add(2, owner="other", state="merged", merged_at=START, closed_at=START)

    service = PRPipelineService(["main"], start_date=DAY, end_date=DAY)
    activity = await service.get_activity(db, "demo", "sample")
    assert db.execute.await_count == 1
    expected = {"created": {3, 4, 5, 9}, "merged": {1, 6}, "closed": {2, 5}}
    assert activity.model_dump() == {key: len(ids) for key, ids in expected.items()}
    for basis, numbers in expected.items():
        page = await service.get_list(db, "demo", "sample", date_basis=basis)
        assert getattr(activity, basis) == page.total
        assert {item.pr_number for item in page.items} == numbers
    created = await service.get_list(db, "demo", "sample")
    assert {item.pr_number for item in created.items} == expected["created"]


@pytest.mark.asyncio
async def test_all_time_and_empty_branches_match_drill_down(pipeline):
    db, add = pipeline
    add(1, created=OLD, state="merged", merged_at=OLD + SECOND, closed_at=OLD + SECOND)
    add(2, branch="release/2", state="closed", closed_at=START)
    add(3, branch="release/2", is_draft=True)
    for branches, expected in [
        (["main", "release/2"], {"created": 3, "merged": 1, "closed": 1}),
        (["missing"], {"created": 0, "merged": 0, "closed": 0}),
    ]:
        service = PRPipelineService(branches, all_time=True)
        activity = await service.get_activity(db, "demo", "sample")
        assert activity.model_dump() == expected
        for basis, count in expected.items():
            page = await service.get_list(db, "demo", "sample", date_basis=basis, page_size=1)
            assert page.total == count
            assert len(page.items) == min(1, count)
