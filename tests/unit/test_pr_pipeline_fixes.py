"""Unit tests for PR pipeline bot review filtering, backfill idempotency, and multi-workflow CI."""

from __future__ import annotations

import os
import secrets
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from database.migrations.pr_pipeline_bot_review_backfill import (
    MIGRATION_VERSION,
    _migrate_sync,
    backfill_pr_reviews_sync,
)
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

os.environ.setdefault("JWT_SECRET", secrets.token_hex(32))

from collector.pr_pipeline import PRPipelineCollector
from infrastructure.persistence.models import CIResult, PullRequest
from pr_pipeline.rules import reviewer_login

START = datetime(2026, 3, 5, 0, 0, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("review", "author"),
    [
        ({"user": {"login": "alice"}, "state": "PENDING"}, "bob"),
        ({"user": {"login": "AuthorName"}, "state": "APPROVED"}, "authorname"),
        ({"user": {"login": "app"}, "state": "APPROVED"}, "bob"),
        ({"user": {"login": "helper", "type": "Bot"}, "state": "APPROVED"}, "bob"),
        ({"user": {"login": "gemini-code-assist[bot]"}, "state": "COMMENTED"}, "bob"),
        ({"user": {"login": "gemini-code-assist"}, "state": "COMMENTED"}, "bob"),
        ({"user": {"login": "Dependabot"}, "state": "APPROVED"}, "bob"),
        ({"user": {"login": "renovate"}, "state": "APPROVED"}, "bob"),
        ({"user": {"login": "github-actions"}, "state": "APPROVED"}, "bob"),
        ({"user": {"login": "pre-commit-ci"}, "state": "APPROVED"}, "bob"),
        ({"user": {"login": "vllm-ascend-bot"}, "state": "APPROVED"}, "bob"),
        ({"user": {"login": "CodeRabbit-Bot"}, "state": "COMMENTED"}, "bob"),
        ({"login": "   ", "state": "APPROVED"}, "bob"),
    ],
)
def test_reviewer_login_filters_bots_self_and_pending(review, author):
    assert reviewer_login(review, author) is None


@pytest.mark.parametrize("login", ["alice", "robotics", "botanist", "reviewer-1"])
def test_reviewer_login_accepts_human_reviewers(login):
    assert reviewer_login({"user": {"login": login, "type": "User"}, "state": "COMMENTED"}, "author") == login


def test_bot_review_backfill_strips_pollution_preserves_rows_and_is_idempotent():
    engine = create_engine("sqlite://")
    PullRequest.__table__.create(engine)
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE migration_history (version VARCHAR(100) PRIMARY KEY)"))

    original_updated = datetime(2026, 3, 6, 8, 30, 0)
    t_bot = START + timedelta(hours=1)
    t_human = START + timedelta(hours=3)
    t_human_approve = START + timedelta(hours=5)

    with Session(engine) as session:
        session.add_all([
            # 1. Bot-only review pollution (gemini-code-assist[bot] + author self comment).
            PullRequest(
                owner="demo",
                repo="sample",
                pr_number=1,
                title="Bot only",
                author="dev1",
                state="open",
                ci_status="success",
                review_status="approved",
                pipeline_stage="merging",
                first_review_at=t_bot,
                first_approved_at=t_bot,
                created_at=START,
                updated_at=original_updated,
                reviewers=[
                    {"id": 1, "login": "gemini-code-assist[bot]", "state": "APPROVED", "submitted_at": t_bot.isoformat()}
                ],
                data={
                    "reviews": [
                        {
                            "id": 1,
                            "user": {"login": "gemini-code-assist[bot]", "type": "Bot"},
                            "state": "APPROVED",
                            "submitted_at": t_bot.isoformat(),
                        },
                        {
                            "id": 2,
                            "user": {"login": "dev1", "type": "User"},
                            "state": "COMMENTED",
                            "submitted_at": t_human.isoformat(),
                        },
                    ]
                },
            ),
            # 2. Mixed bot approval + human comment: bot approval must be stripped, human review kept.
            PullRequest(
                owner="demo",
                repo="sample",
                pr_number=2,
                title="Mixed bot and human",
                author="dev2",
                state="open",
                ci_status="success",
                review_status="approved",
                pipeline_stage="merging",
                first_review_at=t_bot,
                first_approved_at=t_bot,
                created_at=START,
                updated_at=original_updated,
                reviewers=[
                    {"id": 10, "login": "renovate", "state": "APPROVED", "submitted_at": t_bot.isoformat()},
                    {"id": 11, "login": "human-rev", "state": "COMMENTED", "submitted_at": t_human.isoformat()},
                ],
                data={
                    "reviews": [
                        {
                            "id": 10,
                            "user": {"login": "renovate", "type": "User"},
                            "state": "APPROVED",
                            "submitted_at": t_bot.isoformat(),
                        },
                        {
                            "id": 11,
                            "user": {"login": "human-rev", "type": "User", "avatar_url": "https://example.invalid/a.png"},
                            "state": "COMMENTED",
                            "submitted_at": t_human.isoformat(),
                        },
                    ]
                },
            ),
            # 3. Fallback to reviewers when data.reviews is absent.
            PullRequest(
                owner="demo",
                repo="sample",
                pr_number=3,
                title="Legacy reviewers fallback",
                author="dev3",
                state="open",
                ci_status=None,
                review_status="approved",
                pipeline_stage="approved",
                first_review_at=t_bot,
                first_approved_at=t_bot,
                created_at=START,
                updated_at=original_updated,
                reviewers=[
                    {"id": 20, "login": "ascend-bot", "state": "APPROVED", "submitted_at": t_bot.isoformat()},
                ],
                data=None,
            ),
            # 4. Already clean human-approved PR must stay unchanged.
            PullRequest(
                owner="demo",
                repo="sample",
                pr_number=4,
                title="Clean human approved",
                author="dev4",
                state="open",
                ci_status="success",
                review_status="approved",
                pipeline_stage="merging",
                first_review_at=t_human_approve,
                first_approved_at=t_human_approve,
                created_at=START,
                updated_at=original_updated,
                reviewers=[
                    {
                        "id": 30,
                        "login": "robotics",
                        "avatar_url": "",
                        "state": "APPROVED",
                        "submitted_at": t_human_approve.isoformat(),
                    }
                ],
                data={
                    "reviews": [
                        {
                            "id": 30,
                            "user": {"login": "robotics", "type": "User"},
                            "state": "APPROVED",
                            "submitted_at": t_human_approve.isoformat(),
                        }
                    ]
                },
            ),
            # 5. Merged PR with bot-only review keeps pipeline_stage='merged' while stripping bot.
            PullRequest(
                owner="demo",
                repo="sample",
                pr_number=5,
                title="Merged bot review",
                author="dev5",
                state="merged",
                ci_status="success",
                review_status="approved",
                pipeline_stage="merged",
                first_review_at=t_bot,
                first_approved_at=t_bot,
                created_at=START,
                updated_at=original_updated,
                reviewers=[{"id": 40, "login": "github-actions", "state": "APPROVED"}],
                data={"reviews": [{"id": 40, "user": {"login": "github-actions"}, "state": "APPROVED"}]},
            ),
        ])
        session.commit()

    with engine.begin() as conn:
        first = backfill_pr_reviews_sync(conn, batch_size=2)
        assert first == {"scanned": 5, "updated": 4}
        # Re-running the reusable helper directly must update 0 rows.
        second = backfill_pr_reviews_sync(conn, batch_size=2)
        assert second == {"scanned": 5, "updated": 0}

    with Session(engine) as session:
        rows = {
            pr.pr_number: pr
            for pr in session.query(PullRequest).order_by(PullRequest.pr_number).all()
        }
        # Zero rows deleted and updated_at preserved on every row.
        assert set(rows) == {1, 2, 3, 4, 5}
        assert all(pr.updated_at == original_updated for pr in rows.values())

        assert rows[1].reviewers == []
        assert rows[1].first_review_at is None
        assert rows[1].first_approved_at is None
        assert rows[1].review_status == "none"
        assert rows[1].pipeline_stage == "ci_passed"
        assert len(rows[1].data["reviews"]) == 2  # Raw payload preserved.

        assert [r["login"] for r in rows[2].reviewers] == ["human-rev"]
        assert rows[2].first_review_at == t_human.replace(tzinfo=None)
        assert rows[2].first_approved_at is None
        assert rows[2].review_status == "none"
        assert rows[2].pipeline_stage == "ci_passed"

        assert rows[3].reviewers == []
        assert rows[3].first_review_at is None
        assert rows[3].first_approved_at is None
        assert rows[3].review_status == "none"
        assert rows[3].pipeline_stage == "submitted"

        assert [r["login"] for r in rows[4].reviewers] == ["robotics"]
        assert rows[4].review_status == "approved"
        assert rows[4].pipeline_stage == "merging"

        assert rows[5].reviewers == []
        assert rows[5].review_status == "none"
        assert rows[5].pipeline_stage == "merged"

    # Full migration entrypoint records MIGRATION_VERSION and skips on repeat.
    with engine.begin() as conn:
        first_mig = _migrate_sync(conn)
        assert first_mig == {"scanned": 5, "updated": 0, "skipped": 0}
        marker = conn.execute(
            text("SELECT version FROM migration_history WHERE version = :v"),
            {"v": MIGRATION_VERSION},
        ).scalar_one()
        assert marker == MIGRATION_VERSION
        second_mig = _migrate_sync(conn)
        assert second_mig == {"scanned": 0, "updated": 0, "skipped": 1}

    engine.dispose()


@pytest.mark.asyncio
async def test_multi_workflow_ci_aggregation_deduplicates_and_applies_precedence():
    engine = create_engine("sqlite://")
    CIResult.__table__.create(engine)

    t0 = START
    t1 = START + timedelta(minutes=10)
    t2 = START + timedelta(minutes=20)
    t3 = START + timedelta(minutes=30)
    t4 = START + timedelta(minutes=40)

    with Session(engine) as session:
        # Case 1: Earlier workflow failed, newer workflow succeeded -> failure wins & picks failed run_id.
        session.add_all([
            CIResult(
                workflow_name="E2E-A3",
                run_id=1001,
                status="completed",
                conclusion="failure",
                head_sha="sha-fail-beats-pass",
                started_at=t0,
                completed_at=t2,
                created_at=t0,
            ),
            CIResult(
                workflow_name="Lint",
                run_id=1002,
                status="completed",
                conclusion="success",
                head_sha="sha-fail-beats-pass",
                started_at=t1,
                completed_at=t3,
                created_at=t3,
            ),
            # Case 2: Running beats failure & success, prefers running run_id.
            CIResult(
                workflow_name="E2E-A2",
                run_id=2001,
                status="completed",
                conclusion="failure",
                head_sha="sha-running-wins",
                started_at=t0,
                completed_at=t2,
                created_at=t2,
            ),
            CIResult(
                workflow_name="Unit-Test",
                run_id=2002,
                status="in_progress",
                conclusion=None,
                head_sha="sha-running-wins",
                started_at=t1,
                completed_at=None,
                created_at=t1,
            ),
            CIResult(
                workflow_name="Lint",
                run_id=2003,
                status="completed",
                conclusion="success",
                head_sha="sha-running-wins",
                started_at=t2,
                completed_at=t4,
                created_at=t4,
            ),
            # Case 3: Re-run deduplication per workflow_name + soft-deleted failure ignored.
            CIResult(
                workflow_name="E2E-A3",
                run_id=3001,
                status="completed",
                conclusion="failure",
                head_sha="sha-rerun-and-soft-delete",
                started_at=t0,
                completed_at=t1,
                created_at=t0,
            ),
            CIResult(
                workflow_name="E2E-A3",
                run_id=3002,
                status="completed",
                conclusion="success",
                head_sha="sha-rerun-and-soft-delete",
                started_at=t2,
                completed_at=t4,
                created_at=t3,
            ),
            CIResult(
                workflow_name="Lint",
                run_id=3003,
                status="completed",
                conclusion="success",
                head_sha="sha-rerun-and-soft-delete",
                started_at=t1,
                completed_at=t2,
                created_at=t2,
            ),
            CIResult(
                workflow_name="Deleted-Workflow",
                run_id=3004,
                status="completed",
                conclusion="failure",
                head_sha="sha-rerun-and-soft-delete",
                started_at=t0,
                completed_at=t4,
                created_at=t4,
                deleted_at=t4,
            ),
            # Case 4: Success beats cancelled.
            CIResult(
                workflow_name="Lint",
                run_id=4001,
                status="completed",
                conclusion="success",
                head_sha="sha-pass-beats-cancel",
                started_at=t0,
                completed_at=t1,
                created_at=t0,
            ),
            CIResult(
                workflow_name="Optional",
                run_id=4002,
                status="completed",
                conclusion="cancelled",
                head_sha="sha-pass-beats-cancel",
                started_at=t1,
                completed_at=t2,
                created_at=t2,
            ),
            # Case 5: Only soft-deleted row -> falls back to GitHub API.
            CIResult(
                workflow_name="Deleted-Only",
                run_id=5001,
                status="completed",
                conclusion="failure",
                head_sha="sha-all-deleted",
                started_at=t0,
                completed_at=t1,
                created_at=t0,
                deleted_at=t1,
            ),
        ])
        session.commit()

        db = SimpleNamespace(execute=AsyncMock(side_effect=session.execute))
        github = SimpleNamespace(
            get_check_runs_for_sha=AsyncMock(
                return_value=[{"status": "completed", "conclusion": "success", "run_id": 9999}]
            )
        )
        collector = PRPipelineCollector(github, db)

        status1, run1, start1, end1 = await collector._get_ci_status_for_sha("sha-fail-beats-pass", "demo", "sample")
        assert (status1, run1) == ("failure", 1001)
        assert start1 == t0.replace(tzinfo=None)
        assert end1 == t3.replace(tzinfo=None)

        status2, run2, start2, end2 = await collector._get_ci_status_for_sha("sha-running-wins", "demo", "sample")
        assert (status2, run2) == ("in_progress", 2002)
        assert start2 == t0.replace(tzinfo=None)
        assert end2 == t4.replace(tzinfo=None)

        status3, run3, start3, end3 = await collector._get_ci_status_for_sha(
            "sha-rerun-and-soft-delete", "demo", "sample"
        )
        assert (status3, run3) == ("success", 3002)
        assert start3 == t1.replace(tzinfo=None)  # Superseded run 3001 (t0) & deleted 3004 excluded.
        assert end3 == t4.replace(tzinfo=None)

        status4, run4, _, _ = await collector._get_ci_status_for_sha("sha-pass-beats-cancel", "demo", "sample")
        assert (status4, run4) == ("success", 4001)

        github.get_check_runs_for_sha.assert_not_awaited()
        status5, run5, _, _ = await collector._get_ci_status_for_sha("sha-all-deleted", "demo", "sample")
        assert (status5, run5) == ("success", 9999)
        github.get_check_runs_for_sha.assert_awaited_once_with("demo", "sample", "sha-all-deleted")

    engine.dispose()


@pytest.mark.asyncio
async def test_upsert_pr_persists_mergeable_fields_and_filters_new_bot_patterns():
    db = AsyncMock()
    db.execute.return_value = Mock()
    db.execute.return_value.scalar_one_or_none.return_value = None
    db.add = Mock()
    collector = PRPipelineCollector(SimpleNamespace(), db)
    collector._get_ci_status_for_sha = AsyncMock(return_value=("success", 1, None, None))

    pr = {
        "number": 77,
        "title": "Dirty PR",
        "state": "open",
        "created_at": START.isoformat(),
        "updated_at": START.isoformat(),
        "user": {"login": "writer"},
        "commits": [],
        "mergeable": False,
        "mergeable_state": "dirty",
    }
    reviews = [
        {"id": 1, "user": {"login": "gemini-code-assist"}, "state": "APPROVED", "submitted_at": START.isoformat()},
        {"id": 2, "user": {"login": "release-bot"}, "state": "APPROVED", "submitted_at": START.isoformat()},
    ]
    row = await collector._upsert_pr(pr, "demo", "sample", reviews, [])
    assert row is not None
    assert row.reviewers == []
    assert row.review_status == "none"
    assert row.pipeline_stage == "ci_passed"
    assert row.data["mergeable"] is False
    assert row.data["mergeable_state"] == "dirty"
