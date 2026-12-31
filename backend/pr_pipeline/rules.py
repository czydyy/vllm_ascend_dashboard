"""Shared interpretation of PR snapshots, independent of transport and storage."""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

CI_FAILED_STATUSES = ("failure", "failed", "timed_out", "action_required", "startup_failure")
CI_RUNNING_STATUSES = ("queued", "in_progress", "pending", "waiting", "requested")
KNOWN_BOT_LOGINS = frozenset({
    "app",
    "dependabot",
    "renovate",
    "github-actions",
    "pre-commit-ci",
    "gemini-code-assist",
})


def reviewer_login(review: dict[str, Any], author: str) -> str | None:
    """Identify submitted reviews by other people, including comment-only reviews."""
    if not isinstance(review, dict) or str(review.get("state") or "").upper() == "PENDING":
        return None
    user = review.get("user")
    user = user if isinstance(user, dict) else {}
    login = user.get("login") or review.get("login")
    if not isinstance(login, str):
        return None
    normalized = login.strip()
    if not normalized:
        return None
    lower = normalized.lower()
    author_lower = (author or "").strip().lower()
    if lower == author_lower or lower in KNOWN_BOT_LOGINS:
        return None
    if (
        str(user.get("type") or "").strip().lower() == "bot"
        or lower.endswith("[bot]")
        or lower.endswith("-bot")
    ):
        return None
    return normalized


def parse_pr_datetime(value: Any) -> datetime | None:
    """Parse an ISO timestamp string or datetime into UTC."""
    if isinstance(value, datetime):
        return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    except ValueError:
        return None


def calculate_review_status(reviews: Sequence[Any], author: str = "") -> str:
    """Derive PR review status from submitted non-bot, non-author reviews."""
    if not reviews:
        return "none"

    latest_by_user: dict[str, str] = {}
    for review in reviews:
        login = reviewer_login(review, author)
        if not login:
            continue
        state = str(review.get("state") or "").upper()
        if not state or state == "COMMENTED":
            continue
        key = login.lower()
        if state == "DISMISSED":
            latest_by_user.pop(key, None)
        else:
            latest_by_user[key] = state

    # Approval from another reviewer cannot clear a request for changes.
    decisions = latest_by_user.values()
    if "CHANGES_REQUESTED" in decisions:
        return "changes_requested"
    if "APPROVED" in decisions:
        return "approved"
    return "reviewing" if latest_by_user else "none"


def calculate_pipeline_stage_from_fields(
    state: str | None,
    ci_status: str | None,
    review_status: str | None,
) -> str:
    """Derive canonical pipeline stage from PR state, CI status, and review status."""
    if state == "merged":
        return "merged"
    if state == "closed":
        return "closed"
    if state == "open":
        if ci_status in CI_FAILED_STATUSES:
            return "ci_failed"
        if ci_status in CI_RUNNING_STATUSES:
            return "ci_running"
        if ci_status == "success" and review_status == "approved":
            return "merging"
        if ci_status == "success":
            return "ci_passed"
        if review_status == "approved":
            return "approved"
        if review_status in ("changes_requested", "reviewing"):
            return "reviewing"
        return "submitted"
    return "submitted"


def recompute_pr_review_fields(
    reviews: Sequence[Any],
    *,
    author: str,
    created_at: Any = None,
    state: str | None = "open",
    ci_status: str | None = None,
) -> dict[str, Any]:
    """Recompute reviewer summary, timestamps, review_status, and pipeline_stage."""
    created_utc = parse_pr_datetime(created_at)
    reviewers_list: list[dict[str, Any]] = []
    first_review_at: datetime | None = None
    first_approved_at: datetime | None = None

    for review in reviews or ():
        login = reviewer_login(review, author)
        if not login:
            continue
        review_state = str(review.get("state") or "").upper()
        user = review.get("user")
        avatar_url = (
            user.get("avatar_url", "")
            if isinstance(user, dict)
            else review.get("avatar_url", "")
        )
        submitted = parse_pr_datetime(review.get("submitted_at"))
        if submitted and created_utc and submitted < created_utc:
            submitted = None
        reviewers_list.append({
            "id": review.get("id"),
            "login": login,
            "avatar_url": avatar_url if isinstance(avatar_url, str) else "",
            "state": review_state,
            "submitted_at": submitted.isoformat() if submitted else None,
        })
        if submitted and (first_review_at is None or submitted < first_review_at):
            first_review_at = submitted
        if (
            review_state == "APPROVED"
            and submitted
            and (first_approved_at is None or submitted < first_approved_at)
        ):
            first_approved_at = submitted

    review_status = calculate_review_status(reviews or (), author)
    pipeline_stage = calculate_pipeline_stage_from_fields(state, ci_status, review_status)
    return {
        "reviewers": reviewers_list,
        "first_review_at": first_review_at,
        "first_approved_at": first_approved_at,
        "review_status": review_status,
        "pipeline_stage": pipeline_stage,
    }
