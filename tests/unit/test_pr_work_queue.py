"""Exercise work-queue reasons and PR event drill-downs against real SQLite SQL."""

import os
import secrets
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, null
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

os.environ.setdefault("JWT_SECRET", secrets.token_hex(32))

from api.deps import get_current_user, get_db
from api.v1.community_project import router as community_router
from infrastructure.persistence.models import PullRequest, ResourceNpuMetrics
from pr_pipeline.pr_pipeline_service import PRPipelineService
from pr_pipeline.work_queue import _conflict_expr, get_work_queue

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
        def add(
            number,
            *,
            owner="demo",
            repo="sample",
            branch="main",
            created=START,
            state="open",
            title=None,
            author="writer",
            **fields,
        ):
            session.add(PullRequest(
                owner=owner,
                repo=repo,
                pr_number=number,
                title=title or f"Update {number}",
                author=author,
                base_branch=branch,
                created_at=created,
                state=state,
                **fields,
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
    add(3, ci_status="failure", review_status="changes_requested", updated_at=START + timedelta(hours=1))
    add(2, ci_status="pending", review_status="reviewing", updated_at=START + timedelta(hours=2))
    add(
        10,
        created=OLD,
        updated_at=START + timedelta(hours=3),
        ci_status="failure",
        review_status=None,
        data={"body": "sample text"},
    )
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
        query = call.args[0]
        sql = str(query)
        for column in ("author_avatar_base64", "author_email", "reviewers"):
            assert f"pull_requests.{column}" not in sql
        selected = {col.key for col in query.selected_columns}
        assert not (selected & {"data", "labels", "author_avatar_base64", "author_email", "reviewers"})
    assert (result.open_count, result.draft_count, result.total, result.matched) == (4, 1, 3, 3)
    assert result.counts == {
        "changes": 1,
        "ci_failed": 2,
        "first_review": 1,
        "reviewing": 1,
        "ci_running": 1,
        "ci_unknown": 0,
        "conflict": 0,
        "verify": 0,
    }
    # Default sort is updated_desc.
    assert [row.pr_number for row in result.items] == [10, 2]
    assert set(result.items[0].reasons) == {"ci_failed", "first_review"}
    assert set(result.items[1].reasons) == {"ci_running", "reviewing"}
    assert result.items[0].has_conflict is False
    assert result.items[0].updated_at is not None
    assert set(result.items[0].model_dump()) == {
        "pr_number",
        "title",
        "base_branch",
        "author",
        "created_at",
        "updated_at",
        "has_conflict",
        "reasons",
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
    add(1, created=OLD, updated_at=START + timedelta(hours=2), review_status="changes_requested", ci_status="timed_out")
    add(2, updated_at=START + timedelta(hours=1), review_status="approved", ci_status="action_required")
    add(3, updated_at=START, review_status="approved", ci_status="queued")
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
    add(7, ci_status="success", review_status="approved", labels=["Merge-Conflicts"])
    add(8, ci_status="success", review_status="approved", data={"mergeable_state": "dirty"})
    add(9, ci_status="success", review_status="approved", data={"mergeable": False})
    add(10, ci_status="success", review_status="approved", labels=["no-merge-conflicts"], data={"mergeable": True})

    result = await get_work_queue(db, "demo", "sample")
    # Legacy NULL is neither a confirmed draft nor confirmed non-draft.
    assert (result.open_count, result.draft_count, result.total) == (10, 0, 9)
    assert {row.pr_number: set(row.reasons) for row in result.items} == {
        1: {"ci_unknown", "first_review"},
        2: {"reviewing"},
        3: {"ci_unknown"},
        4: {"verify"},
        5: {"changes"},
        7: {"conflict"},
        8: {"conflict"},
        9: {"conflict"},
        10: {"verify"},
    }
    assert {row.pr_number for row in result.items if row.has_conflict} == {7, 8, 9}
    verify = await get_work_queue(db, "demo", "sample", reason="verify")
    assert verify.matched == result.counts["verify"] == 2
    assert {row.pr_number for row in verify.items} == {4, 10}
    conflicts = await get_work_queue(db, "demo", "sample", reason="conflict")
    assert conflicts.matched == result.counts["conflict"] == 3
    assert {row.pr_number for row in conflicts.items} == {7, 8, 9}

    service = PRPipelineService(all_time=True)
    all_open = await service.get_list(db, "demo", "sample", state="open")
    assert all_open.total == result.open_count
    assert next(pr.is_draft for pr in all_open.items if pr.pr_number == 6) is None
    confirmed = await service.get_list(db, "demo", "sample", state="open", is_draft=False)
    assert {pr.pr_number for pr in confirmed.items} == {row.pr_number for row in result.items}


@pytest.mark.asyncio
async def test_work_queue_sort_search_active_days_and_exclude_conflicts(pipeline):
    db, add = pipeline
    now = datetime.now(UTC)
    add(
        101,
        title="Fix scheduler retry",
        author="alice",
        created=now - timedelta(days=40),
        updated_at=now - timedelta(days=2),
        ci_status="failure",
        review_status="approved",
    )
    add(
        102,
        title="Refactor Ascend kernel",
        author="bob",
        created=now - timedelta(days=10),
        updated_at=now - timedelta(days=20),
        ci_status="success",
        review_status="approved",
    )
    add(
        205,
        title="Conflict on Ascend router",
        author="charlie",
        created=now - timedelta(days=5),
        updated_at=now - timedelta(hours=3),
        ci_status="success",
        review_status="approved",
        labels=["merge-conflicts"],
    )
    add(
        206,
        title="Null updated recent created",
        author="alice-dev",
        created=now - timedelta(days=1),
        updated_at=null(),
        ci_status="queued",
        review_status="none",
    )
    add(
        207,
        title="Draft conflict",
        author="alice",
        is_draft=True,
        created=now - timedelta(days=1),
        updated_at=now - timedelta(hours=1),
        labels=["merge-conflicts"],
    )

    # Sort modes.
    updated_desc = await get_work_queue(db, "demo", "sample", sort_by="updated_desc")
    assert [row.pr_number for row in updated_desc.items] == [205, 206, 101, 102]
    created_desc = await get_work_queue(db, "demo", "sample", sort_by="created_desc")
    assert [row.pr_number for row in created_desc.items] == [206, 205, 102, 101]
    created_asc = await get_work_queue(db, "demo", "sample", sort_by="created_asc")
    assert [row.pr_number for row in created_asc.items] == [101, 102, 205, 206]

    # Active window keeps branch open/draft counts intact while filtering queue counts/items.
    recent = await get_work_queue(db, "demo", "sample", active_days=7)
    assert (recent.open_count, recent.draft_count, recent.total, recent.matched) == (5, 1, 3, 3)
    assert [row.pr_number for row in recent.items] == [205, 206, 101]
    assert recent.counts["verify"] == 0
    assert recent.counts["conflict"] == 1

    # Exclude conflicts drops conflicting PRs from total/counts/matched/items, keeping open/draft counts.
    no_conflicts = await get_work_queue(db, "demo", "sample", exclude_conflicts=True)
    assert (no_conflicts.open_count, no_conflicts.draft_count, no_conflicts.total, no_conflicts.matched) == (
        5,
        1,
        3,
        3,
    )
    assert no_conflicts.counts["conflict"] == 0
    assert [row.pr_number for row in no_conflicts.items] == [206, 101, 102]
    no_conflicts_reason = await get_work_queue(
        db, "demo", "sample", reason="conflict", exclude_conflicts=True,
    )
    assert no_conflicts_reason.matched == 0 and no_conflicts_reason.items == []

    # Search matches pr_number (with or without #), title, and author on full route.
    assert [r.pr_number for r in (await get_work_queue(db, "demo", "sample", search="20")).items] == [205, 206]
    assert [r.pr_number for r in (await get_work_queue(db, "demo", "sample", search="#102")).items] == [102]
    assert [r.pr_number for r in (await get_work_queue(db, "demo", "sample", search="ascend")).items] == [205, 102]
    assert [r.pr_number for r in (await get_work_queue(db, "demo", "sample", search="alice")).items] == [206, 101]
    assert (await get_work_queue(db, "demo", "sample", search="%")).total == 0

    # Community mode disables author search so private logins/emails cannot be probed.
    community_author_probe = await get_work_queue(
        db, "demo", "sample", search="alice", allow_author_search=False,
    )
    assert community_author_probe.total == 0 and community_author_probe.items == []
    community_title_search = await get_work_queue(
        db, "demo", "sample", search="ascend", allow_author_search=False,
    )
    assert [r.pr_number for r in community_title_search.items] == [205, 102]


def test_conflict_expr_mysql_sql_never_defaults_missing_mergeable_to_false():
    compiled = str(_conflict_expr(PullRequest).compile(dialect=mysql.dialect()))
    assert "JSON_UNQUOTE" in compiled
    assert "ELSE false END" not in compiled


def test_community_work_queue_endpoint_parity_and_author_privacy():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    PullRequest.__table__.create(engine)
    now = datetime.now(UTC)

    with Session(engine) as session:
        session.add_all([
            PullRequest(
                owner="vllm-project",
                repo="vllm-ascend",
                pr_number=501,
                title="Public fix",
                author="private.user@example.invalid",
                base_branch="main",
                state="open",
                is_draft=False,
                review_status="approved",
                ci_status="success",
                created_at=now - timedelta(days=2),
                updated_at=now - timedelta(hours=2),
            ),
            PullRequest(
                owner="vllm-project",
                repo="vllm-ascend",
                pr_number=502,
                title="Conflicting public PR",
                author="public-dev",
                base_branch="main",
                state="open",
                is_draft=False,
                review_status="approved",
                ci_status="success",
                labels=["merge-conflicts"],
                created_at=now - timedelta(days=1),
                updated_at=now - timedelta(hours=1),
            ),
        ])
        session.commit()

        db = SimpleNamespace(execute=AsyncMock(side_effect=session.execute))
        app = FastAPI()
        app.include_router(community_router, prefix="/api/v1/community")
        app.dependency_overrides[get_db] = lambda: db
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=1, role="user")

        with TestClient(app) as client:
            resp = client.get("/api/v1/community/pull-requests/work-queue?sort_by=updated_desc")
            assert resp.status_code == 200
            data = resp.json()
            assert [item["pr_number"] for item in data["items"]] == [502, 501]
            assert data["items"][0]["has_conflict"] is True
            assert data["items"][0]["reasons"] == ["conflict"]
            assert data["items"][1]["author"] == "—"
            assert data["items"][1]["has_conflict"] is False
            assert data["items"][1]["reasons"] == ["verify"]
            assert data["items"][1]["updated_at"] is not None

            # Searching by private email/login must return zero hits on community route.
            probe = client.get("/api/v1/community/pull-requests/work-queue?search=example.invalid")
            assert probe.status_code == 200
            assert probe.json()["total"] == 0

            # Exclude conflicts + title search work identically on community route.
            filtered = client.get(
                "/api/v1/community/pull-requests/work-queue?exclude_conflicts=true&active_days=7&search=Public"
            )
            assert filtered.status_code == 200
            body = filtered.json()
            assert (body["open_count"], body["total"], body["matched"]) == (2, 1, 1)
            assert [item["pr_number"] for item in body["items"]] == [501]
    engine.dispose()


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
