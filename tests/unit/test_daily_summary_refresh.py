"""Unit tests for DailySummaryService.refresh_pr_issue_status using DailyDataFileStore."""
from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from infrastructure.storage.daily_data_file_store import DailyDataFileStore
from reporting.daily_summary import DailySummaryService


def _make_service(tmp_path: Path, github_client: SimpleNamespace) -> DailySummaryService:
    service = DailySummaryService.__new__(DailySummaryService)
    service.db = AsyncMock()
    service.file_store = DailyDataFileStore(base_dir=tmp_path)
    service.github_client = github_client
    return service


@pytest.mark.asyncio
async def test_refresh_pr_issue_status_returns_zero_when_snapshot_missing(tmp_path: Path):
    github = SimpleNamespace(
        get_pr_detail=AsyncMock(),
        get_issue=AsyncMock(),
    )
    service = _make_service(tmp_path, github)

    result = await service.refresh_pr_issue_status("ascend", date(2026, 10, 1))

    assert result == (0, 0)
    github.get_pr_detail.assert_not_awaited()
    github.get_issue.assert_not_awaited()
    service.db.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_refresh_pr_issue_status_updates_file_store_snapshot_without_db_queries(tmp_path: Path):
    target_date = date(2026, 10, 2)
    github = SimpleNamespace(
        get_pr_detail=AsyncMock(
            return_value={
                "number": 101,
                "state": "closed",
                "merged": True,
                "merged_at": "2026-10-02T10:30:00Z",
                "closed_at": "2026-10-02T10:30:00Z",
                "updated_at": "2026-10-02T10:30:00Z",
                "title": "feat: updated PR title",
                "user": {"login": "alice"},
                "labels": [{"name": "ready"}],
            }
        ),
        get_issue=AsyncMock(
            return_value={
                "number": 202,
                "state": "closed",
                "closed_at": "2026-10-02T11:00:00Z",
                "updated_at": "2026-10-02T11:00:00Z",
                "title": "bug: fixed issue",
                "user": {"login": "bob"},
                "labels": [{"name": "bug"}],
                "comments": 5,
            }
        ),
    )
    service = _make_service(tmp_path, github)

    commits = [{"sha": "abcdef1234567", "short_sha": "abcdef1", "message": "init", "author": "alice"}]
    await service.file_store.save_daily_data(
        project="vllm",
        data_date=target_date,
        prs=[
            {
                "number": 101,
                "title": "feat: old PR title",
                "state": "open",
                "merged": False,
                "merged_at": None,
                "user": {"login": "alice"},
                "labels": [],
                "commits": [{"sha": "c1"}],
            }
        ],
        issues=[
            {
                "number": 202,
                "title": "bug: open issue",
                "state": "open",
                "closed_at": None,
                "user": {"login": "bob"},
                "labels": [],
                "comments": 1,
            }
        ],
        commits=commits,
    )

    pr_count, issue_count = await service.refresh_pr_issue_status("vllm", target_date)

    assert (pr_count, issue_count) == (1, 1)
    github.get_pr_detail.assert_awaited_once_with("vllm-project", "vllm", 101)
    github.get_issue.assert_awaited_once_with("vllm-project", "vllm", 202)
    service.db.execute.assert_not_awaited()
    service.db.commit.assert_not_awaited()

    saved = await service.file_store.load_daily_data("vllm", target_date)
    assert saved is not None
    assert saved["commits"] == commits
    assert saved["counts"] == {"prs": 1, "issues": 1, "commits": 1}

    saved_pr = saved["pull_requests"][0]
    assert saved_pr["state"] == "closed"
    assert saved_pr["merged"] is True
    assert saved_pr["merged_at"] == "2026-10-02T10:30:00Z"
    assert saved_pr["title"] == "feat: updated PR title"
    assert saved_pr["labels"] == [{"name": "ready"}]
    assert saved_pr["commits"] == [{"sha": "c1"}]

    saved_issue = saved["issues"][0]
    assert saved_issue["state"] == "closed"
    assert saved_issue["closed_at"] == "2026-10-02T11:00:00Z"
    assert saved_issue["title"] == "bug: fixed issue"
    assert saved_issue["comments"] == 5


@pytest.mark.asyncio
async def test_refresh_pr_issue_status_tolerates_single_item_github_failure(tmp_path: Path):
    target_date = date(2026, 10, 3)

    async def fake_get_pr(owner: str, repo: str, number: int):
        if number == 1:
            raise RuntimeError("GitHub 502")
        return {
            "number": 2,
            "state": "closed",
            "merged": True,
            "merged_at": "2026-10-03T08:00:00Z",
            "title": "PR #2 merged",
        }

    github = SimpleNamespace(
        get_pr_detail=AsyncMock(side_effect=fake_get_pr),
        get_issue=AsyncMock(return_value=None),
    )
    service = _make_service(tmp_path, github)
    await service.file_store.save_daily_data(
        project="vllm",
        data_date=target_date,
        prs=[
            {"number": 1, "title": "PR #1", "state": "open", "merged_at": None},
            {"number": 2, "title": "PR #2", "state": "open", "merged_at": None},
        ],
        issues=[{"number": 10, "title": "Issue #10", "state": "open"}],
        commits=[],
    )

    pr_count, issue_count = await service.refresh_pr_issue_status("vllm", target_date)

    assert (pr_count, issue_count) == (2, 1)
    saved = await service.file_store.load_daily_data("vllm", target_date)
    assert saved is not None
    assert saved["pull_requests"][0]["state"] == "open"
    assert saved["pull_requests"][1]["state"] == "closed"
    assert saved["pull_requests"][1]["merged_at"] == "2026-10-03T08:00:00Z"
    assert saved["issues"][0]["state"] == "open"
