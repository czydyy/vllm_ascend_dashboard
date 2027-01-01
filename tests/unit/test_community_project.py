"""Exercise the public repository boundary without a database server or network."""

import os
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

os.environ.setdefault("JWT_SECRET", "community-projection-unit-test-only-not-production")

from api.v1 import community_overview
from api.v1 import community_project as views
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
    assert [r.model_dump() for r in await views._contributor_activity(db)] == [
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
    assert len(await views._contributor_activity(db)) == 201
