"""Current non-draft PRs, with independent review and CI observations."""

from collections.abc import Sequence
from typing import Any

from sqlalchemy import and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from contracts.schemas.pr_pipeline import PRWorkItem, PRWorkQueue, PRWorkReason
from infrastructure.persistence.models import PullRequest
from pr_pipeline.rules import CI_FAILED_STATUSES, CI_RUNNING_STATUSES


async def get_work_queue(
    db: AsyncSession,
    owner: str,
    repo: str,
    branches: Sequence[str] | None = None,
    reason: PRWorkReason | None = None,
    page: int = 1,
    page_size: int = 20,
) -> PRWorkQueue:
    pr = PullRequest
    scope = [pr.owner == owner, pr.repo == repo, pr.state == "open"]
    targets = {branch.strip() for branch in branches or () if branch.strip()}
    if targets:
        scope.append(pr.base_branch.in_(sorted(targets)))

    # The last recorded CI result is not proof that all required checks passed.
    review = func.coalesce(pr.review_status, "none")
    ci = func.coalesce(pr.ci_status, "unknown")
    pending_review = review.not_in(("approved", "changes_requested"))
    reasons: dict[PRWorkReason, Any] = {
        "changes": review == "changes_requested",
        "ci_failed": ci.in_(CI_FAILED_STATUSES),
        "first_review": and_(pending_review, pr.first_review_at.is_(None), review != "reviewing"),
        "reviewing": and_(pending_review, pr.first_review_at.is_not(None) | (review == "reviewing")),
        "ci_running": ci.in_(CI_RUNNING_STATUSES),
        "ci_unknown": ci.not_in((*CI_FAILED_STATUSES, *CI_RUNNING_STATUSES, "success")),
        "verify": and_(review == "approved", ci == "success"),
    }
    # Count legacy rows with an unknown draft flag only in the open inventory.
    active = pr.is_draft.is_(False)
    summary = select(
        func.count().label("opened"),
        func.count(case((pr.is_draft.is_(True), 1))).label("drafts"),
        func.count(case((active, 1))).label("total"),
        *(func.count(case((and_(active, test), 1))).label(key) for key, test in reasons.items()),
    ).where(*scope)
    totals = (await db.execute(summary)).mappings().one()
    counts = {key: totals[key] for key in reasons}
    matched = counts[reason] if reason else totals["total"]
    items = []
    offset = (page - 1) * page_size
    if offset < matched:
        rows = select(
            pr.pr_number, pr.title, pr.author, pr.base_branch, pr.created_at,
            *(test.label(key) for key, test in reasons.items()),
        ).where(*scope, active)
        if reason:
            rows = rows.where(reasons[reason])
        rows = rows.order_by(pr.created_at, pr.pr_number).offset(offset).limit(page_size)
        for row in (await db.execute(rows)).mappings():
            items.append(PRWorkItem(
                pr_number=row["pr_number"], title=row["title"], author=row["author"],
                base_branch=row["base_branch"], created_at=row["created_at"],
                reasons=[key for key in reasons if row[key]],
            ))
    return PRWorkQueue(
        open_count=totals["opened"], draft_count=totals["drafts"],
        total=totals["total"], matched=matched, counts=counts, items=items,
    )
