"""Replay the real PR collector and GitHub pagination without network or DB I/O."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from collector import pr_pipeline, pr_pipeline_historical
from collector.pr_pipeline import PRPipelineCollector
from collector.pr_pipeline_historical import PRPipelineHistoricalCollector
from infrastructure.clients.github_client import GitHubAPIError, GitHubClient, GitHubRateLimitError

pytestmark = pytest.mark.asyncio
START = datetime(2026, 1, 1, tzinfo=UTC)


class Clock(datetime):
    current = START

    @classmethod
    def now(cls, tz=None):
        return cls.current


def summary(number, minutes=10, *, age=1, closed_days=None):
    row = {
        "number": number,
        "created_at": (START - timedelta(days=age)).isoformat(),
        "updated_at": (START - timedelta(minutes=minutes)).isoformat(),
        "state": "open" if closed_days is None else "closed",
        "additions": 1,
    }
    if closed_days is not None:
        row["closed_at"] = (START - timedelta(days=closed_days)).isoformat()
    return row


class FakeGitHub(GitHubClient):
    def __init__(self):
        self.rows = []
        self.cancel_check_func = None
        self.pages = []
        self.get_pr_reviews = AsyncMock(return_value=[])
        self.get_pr_commits = AsyncMock(return_value=[])
        self.get_pr_files = AsyncMock(return_value=[])
        self.get_rate_limit_status = AsyncMock(return_value={"core": {"remaining": 5000}})
        self.get_pr_detail = AsyncMock(return_value={"additions": 1, "commits": 2})

    async def _request(self, method, url, params):
        state, sort, page = params["state"], params["sort"], params["page"]
        self.pages.append((state, sort, page))
        rows = [row for row in self.rows if state == "all" or row["state"] == state]
        rows.sort(key=lambda row: row[sort + "_at"], reverse=True)
        return deepcopy(rows[(page - 1) * 100 : page * 100])


class Replay(PRPipelineHistoricalCollector):
    def __init__(self):
        super().__init__(FakeGitHub(), AsyncMock())
        self.db.scalars.return_value = []
        self.state = {}
        self.saved = []

    async def _load_sync_state(self):
        return deepcopy(self.state)

    async def _save_sync_state(self, key, previous, state):
        assert previous == self.state.get(key, {})
        self.state[key] = deepcopy(state)

    async def _upsert_pr(self, pr, *args):
        self.saved.append(pr)
        return pr

    async def tick(self, limit=50, overlap=15):
        try:
            return await self.collect_prs(
                "org", "repo", incremental=True, max_items=limit, lookback_minutes=overlap,
            )
        finally:
            Clock.current += timedelta(minutes=30)

    @property
    def numbers(self):
        return [pr["number"] for pr in self.saved]


@pytest.fixture
def replay(monkeypatch):
    monkeypatch.setattr(Clock, "current", START)
    monkeypatch.setattr(pr_pipeline, "datetime", Clock)
    monkeypatch.setattr(pr_pipeline_historical, "datetime", Clock)
    return Replay()


async def test_same_second_boundary_survives_reorder_and_new_arrivals(replay):
    replay.github.rows = [summary(n) for n in range(1, 102)]
    assert await replay.tick() == 50
    replay.github.rows.reverse()
    replay.github.rows.append(summary(102, minutes=-20))
    assert await replay.tick() == 50
    replay.github.rows.append(summary(103, minutes=-50))
    assert await replay.tick() == 1
    assert await replay.tick() == 2
    assert await replay.tick() == 0
    assert sorted(replay.numbers) == list(range(1, 104))
    assert not replay.state["org/repo"]["last_sync_limited"]


@pytest.mark.parametrize("size", [4, 50, 90])
async def test_completed_scans_advance_even_if_there_are_no_more_changes(replay, size):
    replay.github.rows = [summary(n, minutes=n) for n in range(1, size + 1)]
    for _ in range(6):
        await replay.tick()
    assert replay.numbers == list(range(1, size + 1))
    assert replay.github.get_pr_reviews.await_count == size
    assert replay.state["org/repo"]["seen_updates"] == {}


async def test_overlap_accepts_late_arrivals_and_new_versions_of_same_pr(replay):
    replay.github.rows = [summary(1), summary(2)]
    assert await replay.tick() == 2
    replay.github.rows = [summary(1, minutes=-5), summary(2), summary(3, minutes=2)]
    assert await replay.tick() == 2
    assert replay.numbers == [1, 2, 1, 3]


async def test_legacy_limited_cursor_replays_missing_older_and_newer_rows(replay):
    replay.state["org/repo"] = {
        "last_sync_limited": True,
        "source_updated_at": (START - timedelta(hours=1)).isoformat(),
    }
    replay.github.rows = [summary(1, minutes=90), summary(2, minutes=1)]
    assert await replay.tick() == 2
    assert await replay.tick() == 0
    assert replay.numbers == [2, 1]


@pytest.mark.parametrize("error", [GitHubRateLimitError, GitHubAPIError])
async def test_partial_failure_retries_without_losing_rows_or_replaying_successes(replay, error):
    replay.github.rows = [summary(n) for n in range(1, 5)]
    replay.github.get_pr_reviews.side_effect = [[], error("transient"), []]
    with pytest.raises(error):
        await replay.tick(limit=3)
    pending = replay.state["org/repo"]
    assert pending["source_updated_at"] is None
    assert pending["pending"]["end"] == START.isoformat()
    replay.github.get_pr_reviews.side_effect = None
    # The original time range must survive a long interruption.
    Clock.current += timedelta(days=9)
    await replay.tick(limit=3)
    assert sorted(replay.numbers) == [1, 2, 3, 4]
    assert replay.state["org/repo"]["source_updated_at"] == START.isoformat()


async def test_database_error_rolls_back_and_never_publishes_batch_progress(replay):
    replay.github.rows = [summary(1)]
    replay._upsert_pr = AsyncMock(side_effect=RuntimeError("write failed"))
    with pytest.raises(RuntimeError, match="write failed"):
        await replay.tick()
    replay.db.rollback.assert_awaited_once()
    assert replay.state == {}


async def test_history_uses_all_open_and_actual_close_dates_with_deduplicated_creation_window(replay):
    replay.github.rows = [
        summary(1, age=410),
        summary(2, age=400, closed_days=5),
        summary(3, age=390, closed_days=150),
        summary(4, age=20),
        summary(5, age=30, closed_days=10),
    ]
    counts = await replay.collect_historical("org", "repo", ["A", "B", "C"], months_back=2)
    assert counts == {"phase_a": 2, "phase_b": 2, "phase_c": 0}
    assert sorted(replay.numbers) == [1, 2, 4, 5]
    assert replay.github.pages == [
        ("open", "created", 1), ("closed", "updated", 1), ("all", "created", 1),
    ]
    assert not replay.state


async def test_history_pages_only_once_and_fails_visibly_on_rate_limit(replay):
    replay.github.rows = [summary(n, age=n) for n in range(1, 260)]
    assert await replay.collect_historical("org", "repo", ["C"], months_back=6) == {"phase_c": 180}
    assert replay.github.pages == [("all", "created", 1), ("all", "created", 2)]
    replay.github.get_pr_reviews.side_effect = GitHubRateLimitError("retry")
    with pytest.raises(GitHubRateLimitError):
        await replay.collect_historical("org", "repo", ["C"], months_back=1)


async def test_legacy_created_range_can_start_after_two_newer_pages(replay):
    replay.github.rows = [summary(n, age=n) for n in range(1, 260)]
    await replay.collect_prs("org", "repo", since=START - timedelta(days=1))
    assert replay.numbers == [1]
    rows = await replay.github.get_pull_requests_by_date_range(
        "org", "repo", START - timedelta(days=213), START - timedelta(days=211),
    )
    assert [row["number"] for row in rows] == [211, 212, 213]
    assert all(row["commits"] == [] for row in rows)


async def test_open_inventory_verifies_missing_pr_before_updating_status(replay):
    replay.db.scalars.return_value = [1, 2]
    replay.github.rows = [summary(1, age=510)]
    replay.github.get_pr_detail.return_value = summary(2, age=420, closed_days=2)
    assert await replay.collect_phase_a("org", "repo") == 2
    replay.github.get_pr_detail.assert_awaited_once_with("org", "repo", 2)
    assert [row["state"] for row in replay.saved] == ["open", "closed"]


async def test_slow_worker_cannot_overwrite_newer_sync_state():
    db = AsyncMock()
    other = {"org/other": {"other": "kept"}}
    row = SimpleNamespace(config_value=other)
    db.execute.return_value = Mock()
    db.execute.return_value.scalar_one_or_none.return_value = row
    collector = PRPipelineHistoricalCollector(FakeGitHub(), db)
    await collector._save_sync_state("org/repo", {}, {"progress": 2})
    with pytest.raises(RuntimeError, match="progress changed"):
        await collector._save_sync_state("org/repo", {}, {"progress": 1})
    assert row.config_value == {**other, "org/repo": {"progress": 2}}


@pytest.mark.parametrize(
    ("followup", "expected"),
    [
        ("COMMENTED", "changes_requested"),
        ("PENDING", "changes_requested"),
        ("APPROVED", "approved"),
        ("DISMISSED", "approved"),
    ],
)
async def test_approval_cannot_clear_another_reviewers_request(replay, followup, expected):
    reviews = [
        {"user": {"login": "reviewer-a"}, "state": "CHANGES_REQUESTED"},
        {"user": {"login": "reviewer-b"}, "state": "APPROVED"},
        {"user": {"login": "reviewer-a"}, "state": followup},
    ]
    outcome = replay.calculate_review_status(reviews)
    assert outcome == expected
    if expected == "changes_requested":
        assert replay.calculate_pipeline_stage(
            pr={"state": "open"}, ci_status="success", review_status=outcome,
        ) != "merging"


@pytest.mark.parametrize(
    ("status", "stage"),
    [
        ("queued", "ci_running"), ("pending", "ci_running"), ("waiting", "ci_running"),
        ("requested", "ci_running"), ("in_progress", "ci_running"), ("failure", "ci_failed"),
        ("failed", "ci_failed"), ("timed_out", "ci_failed"), ("action_required", "ci_failed"),
        ("startup_failure", "ci_failed"),
    ],
)
async def test_ci_stage_and_check_run_fallback_match_queue(replay, status, stage):
    run = {"status": status} if stage == "ci_running" else {"status": "completed", "conclusion": status}
    replay.github.get_check_runs_for_sha = AsyncMock(return_value=[
        {"status": "completed", "conclusion": "success"}, run,
    ])
    fallback, *_ = await replay._get_ci_status_from_github("org", "repo", "sample")
    for value in (status, fallback):
        assert replay.calculate_pipeline_stage(
            pr={"state": "open"}, ci_status=value, review_status="approved",
        ) == stage


async def test_only_submitted_reviews_from_other_people_affect_response_and_approval():
    db = AsyncMock()
    db.execute.return_value = Mock()
    db.execute.return_value.scalar_one_or_none.return_value = None
    db.add = Mock()
    collector = PRPipelineCollector(FakeGitHub(), db)
    collector._get_ci_status_for_sha = AsyncMock(return_value=("success", 1, None, None))
    pr = {**summary(1), "user": {"login": "writer"}, "commits": []}
    reviews = [
        {"user": {"login": login, "type": kind}, "state": state, "submitted_at": pr["created_at"]}
        for login, kind, state in [
            ("Writer", "User", "COMMENTED"),
            ("app", "User", "APPROVED"),
            ("ci[bot]", "User", "APPROVED"),
            ("assistant", "Bot", "APPROVED"),
            ("reader", "User", "PENDING"),
        ]
    ]
    row = await collector._upsert_pr(pr, "org", "repo", reviews, [])
    assert row.first_review_at is row.first_approved_at is None
    assert row.review_status == "none" and row.pipeline_stage != "merging"
    assert row.reviewers == []
    reviews += [
        {"id": 11, "user": {"login": "reader"}, "state": "COMMENTED", "submitted_at": "2025-12-31T12:00:00+08:00"},
        {"id": 12, "user": {"login": "robotics"}, "state": "APPROVED", "submitted_at": START.isoformat()},
    ]
    row = await collector._upsert_pr(pr, "org", "repo", reviews, [])
    assert row.first_review_at == START - timedelta(hours=20)
    assert row.first_approved_at == START
    assert row.review_status == "approved" and row.pipeline_stage == "merging"
    assert [review["id"] for review in row.reviewers] == [11, 12]
    assert row.reviewers[0]["submitted_at"] == row.first_review_at.isoformat()
    assert row.data["reviews"] == reviews
