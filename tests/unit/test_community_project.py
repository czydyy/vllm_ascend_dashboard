"""Exercise the public repository boundary without a database server or network."""

import asyncio
import os
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

os.environ.setdefault("JWT_SECRET", "community-projection-unit-test-only-not-production")

from api.v1 import community_overview
from api.v1 import community_project as views
from infrastructure.core.config import settings
from infrastructure.persistence.models import PullRequest

pytestmark = pytest.mark.asyncio


@pytest.fixture
def project_db():
    engine = create_engine("sqlite://")
    try:
        PullRequest.__table__.create(engine)
        with Session(engine) as session:
            db = AsyncMock()
            db.execute = AsyncMock(side_effect=session.execute)
            yield session, db
    finally:
        engine.dispose()


def _pr(number, **fields):
    now = datetime.now(UTC)
    values = {
        "owner": "vllm-project", "repo": "vllm-ascend", "pr_number": number, "author": "alice",
        "title": f"PR {number}", "author_email": "private@example.com", "data": {"sensitive": True},
        "state": "merged", "created_at": now, "updated_at": now, "merged_at": now,
    }
    return PullRequest(**(values | fields))


async def test_overview_counts_only_recent_public_pr_states(project_db):
    session, db = project_db
    instant = datetime.now(UTC)
    session.add_all([
        _pr(n, updated_at=instant, state="open" if n <= 3 else "merged")
        for n in range(1, 202)
    ])
    session.add_all([_pr(202, owner="private", state="open"), _pr(203, repo="other", state="open")])
    counts = await community_overview.overview_pull_requests(db, None)
    assert counts == {"total": 200, "open_count": 2}
    assert list(db.execute.call_args.args[0].selected_columns.keys()) == ["state"]


async def test_only_public_repo_columns_and_public_authors(project_db):
    session, db = project_db
    session.add_all([
        _pr(1), _pr(2, state="open", merged_at=None),
        _pr(3, author="bot-name[bot]", state="closed", merged_at=None),
        _pr(4, created_at=datetime.now(UTC) - timedelta(days=31)),
        _pr(5, author="private@example.com"),
        _pr(6, owner="other-owner"), _pr(7, repo="internal"),
    ])
    prs = await views.pull_requests(db, None)
    assert [r.pr_number for r in prs] == [5, 4, 3, 2, 1]
    assert prs[0].author is None
    assert set(prs[0].model_dump()) == {
        "pr_number", "title", "author", "base_branch", "state", "is_draft",
        "pipeline_stage", "ci_status", "updated_at",
    }
    assert [r.model_dump() for r in await views.contributors(db, None)] == [
        {"author": "alice", "pr_count": 2, "merged_count": 1, "open_count": 1},
        {"author": "bot-name[bot]", "pr_count": 1, "merged_count": 0, "open_count": 0},
    ]
    for call in db.execute.await_args_list:
        statement = call.args[0]
        assert statement.is_select
        assert not {"author_email", "data", "html_url", "author_avatar_base64"}.intersection(
            statement.selected_columns.keys()
        )
    db.commit.assert_not_called()


async def test_project_result_limits(project_db):
    session, db = project_db
    session.add_all([_pr(i, author=f"author-{i}") for i in range(1, 202)])
    assert len(await views.pull_requests(db, None)) == 200
    assert len(await views.contributors(db, None)) == 100
    assert len(await views._contributor_activity(db)) == 201


@pytest.fixture
def github_mock(monkeypatch):
    monkeypatch.setattr(views, "_issue_lock", asyncio.Lock())
    monkeypatch.setattr(views, "_issue_cache", None)
    monkeypatch.setattr(settings, "GITHUB_TOKEN", "must-not-be-sent")
    client = views.GitHubAsyncClient

    def install(handler):
        def create(**kwargs):
            assert not kwargs["credential"]
            assert not kwargs["follow_redirects"]
            assert not kwargs["trust_env"]
            return client(transport=httpx.MockTransport(handler), **kwargs)

        monkeypatch.setattr(views, "GitHubAsyncClient", create)

    return install


async def test_issues_fixed_anonymous_request_checked_results_and_cache(github_mock):
    row = {
        "number": 18, "title": "Public", "state": "open", "comments": 2,
        "user": {"login": "alice", "email": "private@example.com"}, "body": "not returned",
        "html_url": "https://github.com/vllm-project/vllm-ascend/issues/18",
        "repository_url": "https://api.github.com/repos/vllm-project/vllm-ascend",
    }
    requests = []

    async def respond(request):
        requests.append(request)
        await asyncio.sleep(0)
        return httpx.Response(200, json={"items": [
            row, row | {"repository_url": "other"}, row | {"pull_request": {}},
            row | {"html_url": "foreign"}, row | {"number": "invalid"},
        ]})

    github_mock(respond)
    results = await asyncio.gather(*(views.issues(None) for _ in range(5)))
    assert len(requests) == 1
    request = requests[0]
    assert request.method == "GET" and request.url.host == "api.github.com"
    assert request.url.path == "/search/issues"
    assert dict(request.url.params) == {
        "q": "repo:vllm-project/vllm-ascend is:issue", "sort": "updated", "order": "desc", "per_page": "100",
    }
    assert "Authorization" not in request.headers
    for result in results:
        assert [r.model_dump() for r in result] == [{
            "number": 18, "title": "Public", "state": "open", "comments": 2,
            "author": "alice", "updated_at": None,
        }]


@pytest.mark.parametrize("status", [200, 302, 403, 502])
async def test_issues_unavailable_uses_short_negative_cache(github_mock, status):
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(status, text="upstream error details")

    github_mock(respond)
    for _ in range(2):
        with pytest.raises(HTTPException) as error:
            await views.issues(None)
        assert error.value.status_code == 503
        assert "upstream" not in error.value.detail
        assert error.value.headers == {"Retry-After": "60"}
    assert len(requests) == 1
