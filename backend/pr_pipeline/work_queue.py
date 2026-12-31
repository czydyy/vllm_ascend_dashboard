"""Current non-draft PRs, with independent review, CI, and conflict observations."""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import TIMESTAMP, Unicode, and_, case, func, or_, select, type_coerce
from sqlalchemy.ext.asyncio import AsyncSession

from contracts.schemas.pr_pipeline import PRWorkItem, PRWorkQueue, PRWorkReason, PRWorkSortBy
from infrastructure.persistence.models import PullRequest
from pr_pipeline.rules import CI_FAILED_STATUSES, CI_RUNNING_STATUSES


def _conflict_expr(pr: type[PullRequest]) -> Any:
    """Detect merge conflicts across SQLite and MySQL without loading full JSON blobs."""
    labels_text = func.lower(func.coalesce(pr.labels.cast(Unicode), ""))
    mergeable_state = func.lower(func.coalesce(pr.data["mergeable_state"].as_string(), ""))
    mergeable_flag = func.lower(func.coalesce(pr.data["mergeable"].as_string().cast(Unicode), ""))
    return or_(
        labels_text.like('%"merge-conflicts"%'),
        labels_text.like('%"merge-conflict"%'),
        mergeable_state == "dirty",
        mergeable_flag.in_(("false", "0")),
    )


def _search_expr(pr: type[PullRequest], term: str, *, allow_author_search: bool) -> Any:
    number_term = term[1:] if term.startswith("#") and term[1:].isdigit() else term
    predicates = [
        pr.pr_number.cast(Unicode).contains(number_term, autoescape=True),
        pr.title.icontains(term, autoescape=True),
    ]
    if allow_author_search:
        predicates.append(pr.author.icontains(term, autoescape=True))
    return or_(*predicates)


async def get_work_queue(
    db: AsyncSession,
    owner: str,
    repo: str,
    branches: Sequence[str] | None = None,
    reason: PRWorkReason | None = None,
    page: int = 1,
    page_size: int = 20,
    *,
    sort_by: PRWorkSortBy = "updated_desc",
    search: str | None = None,
    active_days: int | None = None,
    exclude_conflicts: bool = False,
    allow_author_search: bool = True,
) -> PRWorkQueue:
    pr = PullRequest
    scope: list[Any] = [pr.owner == owner, pr.repo == repo, pr.state == "open"]
    targets = {branch.strip() for branch in branches or () if branch.strip()}
    if targets:
        scope.append(pr.base_branch.in_(sorted(targets)))

    # The last recorded CI result is not proof that all required checks passed.
    review = func.coalesce(pr.review_status, "none")
    ci = func.coalesce(pr.ci_status, "unknown")
    pending_review = review.not_in(("approved", "changes_requested"))
    conflict = _conflict_expr(pr)
    reasons: dict[PRWorkReason, Any] = {
        "changes": review == "changes_requested",
        "ci_failed": ci.in_(CI_FAILED_STATUSES),
        "first_review": and_(pending_review, pr.first_review_at.is_(None), review != "reviewing"),
        "reviewing": and_(pending_review, pr.first_review_at.is_not(None) | (review == "reviewing")),
        "ci_running": ci.in_(CI_RUNNING_STATUSES),
        "ci_unknown": ci.not_in((*CI_FAILED_STATUSES, *CI_RUNNING_STATUSES, "success")),
        "conflict": conflict,
        "verify": and_(review == "approved", ci == "success", ~conflict),
    }

    # Count legacy rows with an unknown draft flag only in the open inventory.
    # Keep open_count/draft_count scoped to the selected branches while applying
    # search, active_days, and exclude_conflicts consistently across total/counts/items.
    activity_ts = type_coerce(func.coalesce(pr.updated_at, pr.created_at), TIMESTAMP)
    eligible_conditions: list[Any] = [pr.is_draft.is_(False)]
    search_term = (search or "").strip()
    if search_term:
        eligible_conditions.append(_search_expr(pr, search_term, allow_author_search=allow_author_search))
    if active_days is not None:
        cutoff = datetime.now(UTC) - timedelta(days=active_days)
        eligible_conditions.append(activity_ts >= cutoff)
    if exclude_conflicts:
        eligible_conditions.append(~conflict)
    eligible = and_(*eligible_conditions)

    summary = select(
        func.count().label("opened"),
        func.count(case((pr.is_draft.is_(True), 1))).label("drafts"),
        func.count(case((eligible, 1))).label("total"),
        *(func.count(case((and_(eligible, test), 1))).label(key) for key, test in reasons.items()),
    ).where(*scope)
    totals = (await db.execute(summary)).mappings().one()
    counts = {key: totals[key] for key in reasons}
    matched = counts[reason] if reason else totals["total"]
    items = []
    offset = (page - 1) * page_size
    if offset < matched:
        ordering: tuple[Any, ...]
        if sort_by == "created_desc":
            ordering = (pr.created_at.desc(), pr.pr_number.desc())
        elif sort_by == "created_asc":
            ordering = (pr.created_at.asc(), pr.pr_number.asc())
        else:
            ordering = (activity_ts.desc(), pr.created_at.desc(), pr.pr_number.desc())

        rows = select(
            pr.pr_number,
            pr.title,
            pr.author,
            pr.base_branch,
            pr.created_at,
            pr.updated_at,
            *(test.label(key) for key, test in reasons.items()),
        ).where(*scope, eligible)
        if reason:
            rows = rows.where(reasons[reason])
        rows = rows.order_by(*ordering).offset(offset).limit(page_size)
        for row in (await db.execute(rows)).mappings():
            items.append(PRWorkItem(
                pr_number=row["pr_number"],
                title=row["title"],
                author=row["author"],
                base_branch=row["base_branch"],
                created_at=row["created_at"],
                updated_at=row["updated_at"],
                has_conflict=bool(row["conflict"]),
                reasons=[key for key in reasons if row[key]],
            ))
    return PRWorkQueue(
        open_count=totals["opened"],
        draft_count=totals["drafts"],
        total=totals["total"],
        matched=matched,
        counts=counts,
        items=items,
    )
