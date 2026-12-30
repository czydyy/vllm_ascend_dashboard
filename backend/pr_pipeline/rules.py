"""Shared interpretation of PR snapshots, independent of transport and storage."""

from typing import Any

CI_FAILED_STATUSES = ("failure", "failed", "timed_out", "action_required", "startup_failure")
CI_RUNNING_STATUSES = ("queued", "in_progress", "pending", "waiting", "requested")


def reviewer_login(review: dict[str, Any], author: str) -> str | None:
    """Identify submitted reviews by other people, including comment-only reviews."""
    if not isinstance(review, dict) or str(review.get("state")).upper() == "PENDING":
        return None
    user = review.get("user")
    user = user if isinstance(user, dict) else {}
    login = user.get("login") or review.get("login")
    if not isinstance(login, str) or not login or login.lower() in ("app", author.lower()):
        return None
    if str(user.get("type")).lower() == "bot" or login.lower().endswith("[bot]"):
        return None
    return login
