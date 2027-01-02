"""Unit tests for PR pipeline collection hardening, CI aggregation, reconciliation, queries, and migration."""

from __future__ import annotations

import os
import secrets
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session

os.environ.setdefault("JWT_SECRET", secrets.token_hex(32))

from database.migrations.pr_pipeline_updated_at_and_indexes import (  # noqa: E402
    CI_RESULTS_HEAD_SHA_INDEX,
    MIGRATION_VERSION,
    _migrate_sync,
    backfill_pr_updated_at_sync,
    ensure_ci_results_head_sha_index_sync,
)

from api.v1 import pr_pipeline as pr_pipeline_api  # noqa: E402
from collector import pr_pipeline  # noqa: E402
from collector.ci import CICollector  # noqa: E402
from collector.pr_pipeline import MAX_PR_CONSECUTIVE_FAILURES, PRPipelineCollector  # noqa: E402
from infrastructure.clients.github_client import (  # noqa: E402
    GitHubAPIError,
    GitHubClient,
    GitHubRateLimitError,
)
from infrastructure.core.config import settings  # noqa: E402
from infrastructure.persistence.models import (  # noqa: E402
    CIJob,
    CIResult,
    PullRequest,
    ResourceNpuMetrics,
)
from pr_pipeline.pr_pipeline_service import PRPipelineService  # noqa: E402
from pr_pipeline.rules import aggregate_github_checks, extract_actions_run_id  # noqa: E402

START = datetime(2026, 5, 1, 10, 0, 0, tzinfo=UTC)


@pytest.mark.asyncio
async def test_github_client_paginates_check_runs_commits_and_fetches_commit_status():
    client = GitHubClient("test-token")
    calls: list[tuple[str, dict | None]] = []

    async def fake_request(_method, url, params=None, **_kwargs):
        calls.append((url, dict(params or {})))
        if url.endswith("/check-runs"):
            page = (params or {}).get("page", 1)
            if page == 1:
                return {
                    "total_count": 102,
                    "check_runs": [{"id": i, "name": f"c-{i}", "status": "completed", "conclusion": "success"} for i in range(100)],
                }
            return {
                "total_count": 102,
                "check_runs": [{"id": 100 + i, "name": f"c-{100 + i}", "status": "completed", "conclusion": "success"} for i in range(2)],
            }
        if url.endswith("/commits"):
            page = (params or {}).get("page", 1)
            if page == 1:
                return [{"sha": f"s-{i}"} for i in range(100)]
            return [{"sha": f"s-{100 + i}"} for i in range(5)]
        if url.endswith("/status"):
            return {"state": "success", "statuses": [{"context": "cla", "state": "success"}]}
        raise AssertionError(f"Unexpected url: {url}")

    client._request = fake_request
    try:
        checks = await client.get_check_runs_for_sha("o", "r", "abcdef123456")
        commits = await client.get_pr_commits("o", "r", 42)
        combined = await client.get_commit_status_for_sha("o", "r", "abcdef123456")
    finally:
        await client.close()

    assert len(checks) == 102
    assert len(commits) == 105
    assert combined["state"] == "success"
    assert len(combined["statuses"]) == 1


def test_aggregate_github_checks_deduplicates_reruns_parses_run_id_and_merges_commit_statuses():
    t0 = START
    t1 = START + timedelta(minutes=10)
    t2 = START + timedelta(minutes=20)
    t3 = START + timedelta(minutes=30)

    assert extract_actions_run_id("https://github.com/o/r/actions/runs/987654321/job/111") == 987654321
    assert extract_actions_run_id("https://example.invalid/ci") is None

    # 1. Failed check rerun and passed -> deduplicated to success, run_id extracted from details_url.
    ci_status, run_id, started_at, completed_at = aggregate_github_checks(
        [
            {
                "id": 10,
                "name": "E2E-A3",
                "status": "completed",
                "conclusion": "failure",
                "started_at": t0.isoformat(),
                "completed_at": t1.isoformat(),
                "details_url": "https://github.com/o/r/actions/runs/11111/job/1",
            },
            {
                "id": 20,
                "name": "E2E-A3",
                "status": "completed",
                "conclusion": "success",
                "started_at": t2.isoformat(),
                "completed_at": t3.isoformat(),
                "details_url": "https://github.com/o/r/actions/runs/22222/job/2",
            },
        ]
    )
    assert (ci_status, run_id) == ("success", 22222)
    assert started_at == t2
    assert completed_at == t3

    # 2. Newer running attempt (completed_at=None) overrides older completed attempt.
    ci_status2, run_id2, _, _ = aggregate_github_checks(
        [
            {
                "id": 10,
                "name": "E2E-A3",
                "status": "completed",
                "conclusion": "success",
                "started_at": t0.isoformat(),
                "completed_at": t1.isoformat(),
                "details_url": "https://github.com/o/r/actions/runs/11111/job/1",
            },
            {
                "id": 20,
                "name": "E2E-A3",
                "status": "in_progress",
                "conclusion": None,
                "started_at": t2.isoformat(),
                "completed_at": None,
                "details_url": "https://github.com/o/r/actions/runs/33333/job/3",
            },
        ]
    )
    assert (ci_status2, run_id2) == ("in_progress", 33333)

    # 3. Commit status failure overrides passing check runs (and deduplicates by context).
    ci_status3, run_id3, _, _ = aggregate_github_checks(
        [
            {
                "id": 1,
                "name": "Lint",
                "status": "completed",
                "conclusion": "success",
                "started_at": t0.isoformat(),
                "completed_at": t1.isoformat(),
                "details_url": "https://github.com/o/r/actions/runs/44444/job/1",
            }
        ],
        [
            {
                "id": 1,
                "context": "external/ascend",
                "state": "failure",
                "created_at": t0.isoformat(),
                "updated_at": t1.isoformat(),
            },
            {
                "id": 2,
                "context": "external/ascend",
                "state": "success",
                "created_at": t2.isoformat(),
                "updated_at": t2.isoformat(),
            },
            {
                "id": 3,
                "context": "cla/check",
                "state": "failure",
                "created_at": t1.isoformat(),
                "updated_at": t2.isoformat(),
            },
        ],
    )
    assert ci_status3 == "failure"
    assert run_id3 == 44444


@pytest.mark.asyncio
async def test_ci_status_ignores_schedule_runs_and_supports_prefer_github():
    engine = create_engine("sqlite://")
    CIResult.__table__.create(engine)
    with Session(engine) as session:
        session.add_all([
            CIResult(
                workflow_name="Nightly-A3",
                run_id=7001,
                status="completed",
                conclusion="failure",
                event="schedule",
                head_sha="sha-schedule-only",
                started_at=START,
                completed_at=START + timedelta(minutes=10),
                created_at=START,
            ),
            CIResult(
                workflow_name="PR-CI",
                run_id=7002,
                status="in_progress",
                conclusion=None,
                event="pull_request",
                head_sha="sha-stale-local",
                started_at=START,
                completed_at=None,
                created_at=START,
            ),
        ])
        session.commit()

        db = SimpleNamespace(execute=AsyncMock(side_effect=session.execute))
        github = SimpleNamespace(
            get_check_runs_for_sha=AsyncMock(
                return_value=[
                    {
                        "id": 99,
                        "name": "PR-CI",
                        "status": "completed",
                        "conclusion": "success",
                        "started_at": START.isoformat(),
                        "completed_at": (START + timedelta(minutes=5)).isoformat(),
                        "details_url": "https://github.com/demo/sample/actions/runs/88888/job/1",
                    }
                ]
            ),
            get_commit_status_for_sha=AsyncMock(return_value={"statuses": []}),
        )
        collector = PRPipelineCollector(github, db)

        # Schedule run on sha-schedule-only must NOT hijack PR CI -> falls back to GitHub.
        st1, run1, _, _ = await collector._get_ci_status_for_sha("sha-schedule-only", "demo", "sample")
        assert (st1, run1) == ("success", 88888)

        # prefer_github=True bypasses stale local in_progress row and gets live GitHub result.
        st2, run2, _, _ = await collector._get_ci_status_for_sha(
            "sha-stale-local", "demo", "sample", prefer_github=True
        )
        assert (st2, run2) == ("success", 88888)
    engine.dispose()


@pytest.mark.asyncio
async def test_upsert_stores_github_updated_at_preserves_avatar_and_skips_pr_files():
    engine = create_engine("sqlite://")
    PullRequest.__table__.create(engine)
    CIResult.__table__.create(engine)

    gh_created = datetime(2026, 4, 1, 8, 0, 0, tzinfo=UTC)
    gh_updated = datetime(2026, 4, 3, 12, 30, 0, tzinfo=UTC)

    with Session(engine) as session:
        db = SimpleNamespace(
            execute=AsyncMock(side_effect=session.execute),
            add=session.add,
            commit=AsyncMock(side_effect=session.commit),
            rollback=AsyncMock(side_effect=session.rollback),
        )
        github = SimpleNamespace(
            get_pr_reviews=AsyncMock(return_value=[]),
            get_pr_commits=AsyncMock(return_value=[]),
            get_pr_files=AsyncMock(side_effect=AssertionError("get_pr_files should not be called")),
            get_pr_detail=AsyncMock(
                return_value={
                    "number": 101,
                    "title": "Add kernel",
                    "state": "open",
                    "created_at": gh_created.isoformat(),
                    "updated_at": gh_updated.isoformat(),
                    "user": {"login": "alice", "avatar_url": "https://example.invalid/a.png"},
                    "head": {"ref": "feat", "sha": "abc123"},
                    "base": {"ref": "main"},
                    "additions": 12,
                    "deletions": 3,
                    "changed_files": 4,
                    "mergeable": True,
                    "mergeable_state": "clean",
                    "labels": [],
                }
            ),
            get_check_runs_for_sha=AsyncMock(return_value=[]),
        )
        collector = PRPipelineCollector(github, db)
        collector._download_avatar_base64 = AsyncMock(return_value=(True, "data:image/png;base64,AAA"))

        await collector._collect_pr(
            "demo",
            "sample",
            {"number": 101, "updated_at": gh_updated.isoformat(), "created_at": gh_created.isoformat()},
        )
        session.commit()

        row = session.query(PullRequest).filter_by(pr_number=101).one()
        assert row.updated_at == gh_updated.replace(tzinfo=None)
        assert row.author_avatar_base64 == "data:image/png;base64,AAA"
        assert row.data["files_count"] == 4
        assert collector._download_avatar_base64.await_count == 1

        # Re-upserting with same avatar URL reuses cached avatar without re-downloading.
        await collector._collect_pr(
            "demo",
            "sample",
            {"number": 101, "updated_at": gh_updated.isoformat(), "created_at": gh_created.isoformat()},
        )
        session.commit()
        assert collector._download_avatar_base64.await_count == 1

        # Mutating ci_status on ORM row must NOT overwrite PullRequest.updated_at.
        row.ci_status = "success"
        session.commit()
        session.refresh(row)
        assert row.updated_at == gh_updated.replace(tzinfo=None)

    engine.dispose()


@pytest.mark.asyncio
async def test_poison_pill_pr_skipped_after_max_failures_and_sets_has_more(monkeypatch):
    class FixedClock(datetime):
        current = START

        @classmethod
        def now(cls, tz=None):
            return cls.current

    monkeypatch.setattr(pr_pipeline, "datetime", FixedClock)

    rows = [
        {"number": 1, "created_at": (START - timedelta(days=1)).isoformat(), "updated_at": (START - timedelta(minutes=5)).isoformat(), "state": "open", "additions": 1, "commits": []},
        {"number": 2, "created_at": (START - timedelta(days=1)).isoformat(), "updated_at": (START - timedelta(minutes=10)).isoformat(), "state": "open", "additions": 1, "commits": []},
        {"number": 3, "created_at": (START - timedelta(days=1)).isoformat(), "updated_at": (START - timedelta(minutes=15)).isoformat(), "state": "open", "additions": 1, "commits": []},
        {"number": 4, "created_at": (START - timedelta(days=1)).isoformat(), "updated_at": (START - timedelta(minutes=20)).isoformat(), "state": "open", "additions": 1, "commits": []},
        {"number": 5, "created_at": (START - timedelta(days=1)).isoformat(), "updated_at": (START - timedelta(minutes=25)).isoformat(), "state": "open", "additions": 1, "commits": []},
        {"number": 6, "created_at": (START - timedelta(days=1)).isoformat(), "updated_at": (START - timedelta(minutes=30)).isoformat(), "state": "open", "additions": 1, "commits": []},
    ]

    class PoisonGitHub(GitHubClient):
        def __init__(self):
            self.cancel_check_func = None
            self.rate_limit_once = True
            self.get_pr_reviews = AsyncMock(side_effect=self._reviews)
            self.get_pr_commits = AsyncMock(return_value=[])
            self.get_pr_detail = AsyncMock(return_value={"additions": 1})

        async def _reviews(self, _o, _r, number):
            if number == 2:
                if self.rate_limit_once:
                    self.rate_limit_once = False
                    raise GitHubRateLimitError("rate limited")
                raise GitHubAPIError("422 unprocessable")
            return []

        async def _request(self, _m, _u, params):
            return deepcopy(rows if params["page"] == 1 else [])

    class CollectorReplay(PRPipelineCollector):
        def __init__(self):
            super().__init__(PoisonGitHub(), AsyncMock())
            self.state = {}
            self.saved = []

        async def _load_sync_state(self):
            return deepcopy(self.state)

        async def _save_sync_state(self, key, previous, state):
            assert previous == self.state.get(key, {})
            self.state[key] = deepcopy(state)

        async def _upsert_pr(self, pr, *args):
            self.saved.append(pr["number"])
            return pr

    c = CollectorReplay()

    # Rate limit must NOT increment failed_attempts or skip PR #2.
    with pytest.raises(GitHubRateLimitError):
        await c.collect_prs("org", "repo", incremental=True, max_items=2)
    assert "failed_attempts" not in c.state["org/repo"]
    assert c.last_sync_has_more is False

    # First 2 non-rate-limit API failures keep PR #2 pending (syncing PR #3 and #4 along the way).
    for attempt in range(1, MAX_PR_CONSECUTIVE_FAILURES):
        with pytest.raises(GitHubAPIError):
            await c.collect_prs("org", "repo", incremental=True, max_items=2)
        assert c.state["org/repo"]["failed_attempts"]["2"] == attempt
        assert c.state["org/repo"]["source_updated_at"] is None

    # Attempt 3 skips poison-pill PR #2, syncs PR #5, and sets last_sync_has_more=True for PR #6!
    count = await c.collect_prs("org", "repo", incremental=True, max_items=2)
    assert count == 1
    assert "failed_attempts" not in c.state["org/repo"]
    assert c.last_sync_has_more is True

    # Final drain batch syncs PR #6, advances watermark, and clears last_sync_has_more.
    final_count = await c.collect_prs("org", "repo", incremental=True, max_items=2)
    assert final_count == 1
    assert c.state["org/repo"]["source_updated_at"] == START.isoformat()
    assert c.last_sync_has_more is False
    assert sorted(c.saved) == [1, 3, 4, 5, 6]


@pytest.mark.asyncio
async def test_refresh_open_pr_states_and_reconcile_open_prs_and_ci_backsync():
    engine = create_engine("sqlite://")
    PullRequest.__table__.create(engine)
    CIResult.__table__.create(engine)

    old_updated = datetime(2026, 4, 20, 10, 0, 0, tzinfo=UTC)
    with Session(engine) as session:
        session.add_all([
            # Open PR stuck in ci_running with mergeable=None
            PullRequest(
                owner="demo",
                repo="sample",
                pr_number=10,
                title="Stuck PR",
                author="alice",
                state="open",
                is_draft=False,
                head_sha="sha-10",
                base_branch="main",
                ci_status="in_progress",
                review_status="approved",
                pipeline_stage="ci_running",
                created_at=old_updated - timedelta(days=2),
                updated_at=old_updated,
                data={"mergeable": None, "mergeable_state": "unknown", "updated_at": old_updated.isoformat()},
            ),
            # Ghost open PR that was actually merged remotely (already has settled CI + mergeable)
            PullRequest(
                owner="demo",
                repo="sample",
                pr_number=11,
                title="Ghost open PR",
                author="bob",
                state="open",
                is_draft=False,
                head_sha="sha-11",
                base_branch="main",
                ci_status="success",
                review_status="approved",
                pipeline_stage="merging",
                created_at=old_updated - timedelta(days=5),
                updated_at=old_updated,
                data={
                    "mergeable": True,
                    "mergeable_state": "clean",
                    "updated_at": old_updated.isoformat(),
                },
            ),
        ])
        session.commit()

        db = SimpleNamespace(
            execute=AsyncMock(side_effect=session.execute),
            add=session.add,
            commit=AsyncMock(side_effect=session.commit),
            rollback=AsyncMock(side_effect=session.rollback),
        )
        github = SimpleNamespace(
            get_pr_detail=AsyncMock(
                side_effect=lambda _o, _r, num: (
                    {
                        "number": 10,
                        "state": "open",
                        "draft": False,
                        "head": {"ref": "feat-10", "sha": "sha-10"},
                        "base": {"ref": "main"},
                        "mergeable": False,
                        "mergeable_state": "dirty",
                        "labels": [{"name": "merge-conflicts"}],
                        "updated_at": old_updated.isoformat(),
                    }
                    if num == 10
                    else {
                        "number": 11,
                        "title": "Ghost open PR",
                        "state": "closed",
                        "merged": True,
                        "merged_at": (old_updated + timedelta(days=1)).isoformat(),
                        "closed_at": (old_updated + timedelta(days=1)).isoformat(),
                        "created_at": (old_updated - timedelta(days=5)).isoformat(),
                        "updated_at": (old_updated + timedelta(days=1)).isoformat(),
                        "user": {"login": "bob", "avatar_url": ""},
                        "head": {"ref": "feat-11", "sha": "sha-11"},
                        "base": {"ref": "main"},
                        "additions": 5,
                        "deletions": 1,
                        "changed_files": 1,
                        "labels": [],
                    }
                )
            ),
            get_pr_reviews=AsyncMock(return_value=[]),
            get_pr_commits=AsyncMock(return_value=[]),
            get_check_runs_for_sha=AsyncMock(
                return_value=[
                    {
                        "id": 500,
                        "name": "PR-Tests",
                        "status": "completed",
                        "conclusion": "success",
                        "started_at": old_updated.isoformat(),
                        "completed_at": (old_updated + timedelta(minutes=15)).isoformat(),
                        "details_url": "https://github.com/demo/sample/actions/runs/55500/job/1",
                    }
                ]
            ),
            get_commit_status_for_sha=AsyncMock(return_value={"statuses": []}),
        )

        async def iter_open(_o, _r, *, state="open", sort="updated"):
            assert state == "open"
            yield [
                {
                    "number": 10,
                    "state": "open",
                    "updated_at": old_updated.isoformat(),
                    "head": {"sha": "sha-10"},
                }
            ]

        github.iter_pull_request_pages = iter_open

        collector = PRPipelineCollector(github, db)
        collector._load_sync_state = AsyncMock(return_value={})
        collector._save_sync_state = AsyncMock()

        ref_stats = await collector.refresh_open_pr_states("demo", "sample", max_items=10)
        assert ref_stats["checked"] >= 1
        assert ref_stats["updated"] >= 1

        pr10 = session.query(PullRequest).filter_by(pr_number=10).one()
        assert pr10.ci_status == "success"
        assert pr10.ci_workflow_run_id == 55500
        assert pr10.pipeline_stage == "merging"
        assert pr10.data["mergeable"] is False
        assert pr10.data["mergeable_state"] == "dirty"
        assert pr10.updated_at == old_updated.replace(tzinfo=None)

        rec_stats = await collector.reconcile_open_prs("demo", "sample", max_reconcile=10)
        assert rec_stats["ghosts_found"] == 1
        assert rec_stats["reconciled_ghosts"] == 1

        pr11 = session.query(PullRequest).filter_by(pr_number=11).one()
        assert pr11.state == "merged"
        assert pr11.pipeline_stage == "merged"

        # Test CICollector PR back-propagation without touching updated_at
        session.add(
            CIResult(
                workflow_name="PR-Tests",
                run_id=99901,
                status="completed",
                conclusion="failure",
                event="pull_request",
                head_sha="sha-10",
                started_at=old_updated,
                completed_at=old_updated + timedelta(minutes=25),
                created_at=old_updated + timedelta(minutes=25),
            )
        )
        session.commit()
        ci_collector = CICollector(github, db)
        synced = await ci_collector._sync_pull_request_ci_for_shas({"sha-10"})
        session.commit()
        assert synced == 1
        session.refresh(pr10)
        assert pr10.ci_status == "failure"
        assert pr10.ci_workflow_run_id == 99901
        assert pr10.pipeline_stage == "ci_failed"
        assert pr10.updated_at == old_updated.replace(tzinfo=None)

    engine.dispose()


@pytest.mark.asyncio
async def test_query_fixes_exact_label_company_subdomain_soft_delete_npu_and_dynamic_repo(monkeypatch):
    engine = create_engine("sqlite://")
    PullRequest.__table__.create(engine)
    CIResult.__table__.create(engine)
    CIJob.__table__.create(engine)
    ResourceNpuMetrics.__table__.create(engine)

    with Session(engine) as session:
        session.add_all([
            PullRequest(
                owner="demo",
                repo="sample",
                pr_number=1,
                title="Exact bug",
                author="huawei_sub",
                author_email="DEV@SZ.HUAWEI.COM",
                state="open",
                labels=["bug", "优先级高"],
                head_sha="sha-npu",
                created_at=START,
                updated_at=START,
            ),
            PullRequest(
                owner="demo",
                repo="sample",
                pr_number=2,
                title="Substring bugfix",
                author="community_dev",
                author_email="dev@example.invalid",
                state="open",
                labels=["bugfix"],
                created_at=START,
                updated_at=START,
            ),
            CIResult(
                workflow_name="PR-Deleted",
                run_id=8001,
                status="queued",
                event="pull_request",
                head_sha="sha-npu",
                created_at=START + timedelta(minutes=5),
                deleted_at=START + timedelta(minutes=6),
            ),
            CIJob(
                job_id=80011,
                run_id=8001,
                workflow_name="PR-Deleted",
                job_name="deleted a3-8 card",
                runner_labels='["linux-aarch64-a3-8"]',
                status="queued",
            ),
        ])
        session.commit()

        db = SimpleNamespace(execute=AsyncMock(side_effect=session.execute))
        service = PRPipelineService(all_time=True)
        service._get_npu_stats = AsyncMock(return_value={})

        # Exact label matching: "bug" must NOT match "bugfix"; Chinese label works too.
        bug_page = await service.get_list(db, "demo", "sample", label="bug")
        assert [pr.pr_number for pr in bug_page.items] == [1]
        zh_page = await service.get_list(db, "demo", "sample", label="优先级高")
        assert [pr.pr_number for pr in zh_page.items] == [1]

        # Author company SQL filter matches subdomains + case-insensitively like detect_company().
        hw_authors = await service.get_contributors(db, "demo", "sample", type="author", company="华为", include_emails=False)
        assert [c.username for c in hw_authors.items] == ["huawei_sub"]
        none_authors = await service.get_contributors(db, "demo", "sample", type="author", company="none", include_emails=False)
        assert [c.username for c in none_authors.items] == ["community_dev"]

        # Soft-deleted CIResult must be excluded from _get_npu_stats.
        real_service = PRPipelineService()
        pr1 = session.query(PullRequest).filter_by(pr_number=1).one()
        npu_stats = await real_service._get_npu_stats(db, [pr1])
        assert npu_stats[1]["planned_npu"] == 0.0

    engine.dispose()

    # Dynamic repo coordinates in api/v1/pr_pipeline.py
    monkeypatch.setattr(settings, "GITHUB_OWNER", "new-owner")
    monkeypatch.setattr(settings, "GITHUB_REPO", "new-repo")
    assert pr_pipeline_api._target_repo() == ("new-owner", "new-repo")


def test_pr_updated_at_and_head_sha_index_migration_is_idempotent():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        # Create ci_results WITHOUT head_sha index to test migration adds it.
        conn.execute(text("CREATE TABLE ci_results (id INTEGER PRIMARY KEY, head_sha VARCHAR(100))"))
        conn.execute(text("CREATE TABLE migration_history (version VARCHAR(100) PRIMARY KEY)"))
    PullRequest.__table__.create(engine)

    ingested_time = datetime(2026, 6, 1, 0, 0, 0)
    real_gh_updated = datetime(2026, 1, 15, 9, 30, 0, tzinfo=UTC)

    with Session(engine) as session:
        session.add_all([
            PullRequest(
                owner="demo",
                repo="sample",
                pr_number=1,
                title="Polluted updated_at",
                author="a",
                state="open",
                created_at=datetime(2026, 1, 1, 0, 0, 0),
                updated_at=ingested_time,
                data={"updated_at": real_gh_updated.isoformat()},
            ),
            PullRequest(
                owner="demo",
                repo="sample",
                pr_number=2,
                title="No data.updated_at",
                author="b",
                state="open",
                created_at=datetime(2026, 1, 1, 0, 0, 0),
                updated_at=ingested_time,
                data={},
            ),
        ])
        session.commit()

    with engine.begin() as conn:
        assert ensure_ci_results_head_sha_index_sync(conn) is True
        assert ensure_ci_results_head_sha_index_sync(conn) is False
        idx_names = {idx["name"] for idx in inspect(conn).get_indexes("ci_results")}
        assert CI_RESULTS_HEAD_SHA_INDEX in idx_names

        bf1 = backfill_pr_updated_at_sync(conn, batch_size=1)
        assert bf1 == {"scanned": 2, "updated": 1}
        bf2 = backfill_pr_updated_at_sync(conn, batch_size=1)
        assert bf2 == {"scanned": 2, "updated": 0}

    with Session(engine) as session:
        pr1 = session.query(PullRequest).filter_by(pr_number=1).one()
        pr2 = session.query(PullRequest).filter_by(pr_number=2).one()
        assert pr1.updated_at == real_gh_updated.replace(tzinfo=None)
        assert pr2.updated_at == ingested_time

    with engine.begin() as conn:
        m1 = _migrate_sync(conn)
        assert m1["skipped"] == 0
        marker = conn.execute(
            text("SELECT version FROM migration_history WHERE version = :v"),
            {"v": MIGRATION_VERSION},
        ).scalar_one()
        assert marker == MIGRATION_VERSION
        m2 = _migrate_sync(conn)
        assert m2["skipped"] == 1

    engine.dispose()
