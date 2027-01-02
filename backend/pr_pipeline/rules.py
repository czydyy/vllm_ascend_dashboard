"""Shared interpretation of PR snapshots, independent of transport and storage."""

import re
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

CI_FAILED_STATUSES = ("failure", "failed", "timed_out", "action_required", "startup_failure")
CI_RUNNING_STATUSES = ("queued", "in_progress", "pending", "waiting", "requested")
PR_CI_EVENTS = ("pull_request", "pull_request_target", "push")
_ACTIONS_RUN_ID_RE = re.compile(r"/actions/runs/(\d+)")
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


def extract_actions_run_id(url: Any) -> int | None:
    """Extract GitHub Actions workflow run ID from a check-run or status URL."""
    if not isinstance(url, str) or not url:
        return None
    match = _ACTIONS_RUN_ID_RE.search(url)
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def _coerce_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _ci_row_sort_key(row: Any) -> tuple[float, float, int, int]:
    created = parse_pr_datetime(getattr(row, "created_at", None))
    started = parse_pr_datetime(getattr(row, "started_at", None))
    return (
        created.timestamp() if created else float("-inf"),
        started.timestamp() if started else float("-inf"),
        int(getattr(row, "run_id", None) or 0),
        int(getattr(row, "id", None) or 0),
    )


def aggregate_ci_result_rows(
    rows: Sequence[Any],
) -> tuple[str | None, int | None, datetime | None, datetime | None]:
    """Aggregate local CIResult rows per workflow_name using running > failed > success precedence."""
    latest_by_workflow: dict[str, Any] = {}
    for row in rows:
        if getattr(row, "deleted_at", None) is not None:
            continue
        workflow_key = (
            str(getattr(row, "workflow_name", None) or "").strip()
            or f"__run_{getattr(row, 'run_id', None) or id(row)}"
        )
        previous = latest_by_workflow.get(workflow_key)
        if previous is None or _ci_row_sort_key(row) > _ci_row_sort_key(previous):
            latest_by_workflow[workflow_key] = row

    if not latest_by_workflow:
        return (None, None, None, None)

    deduped = sorted(latest_by_workflow.values(), key=_ci_row_sort_key, reverse=True)
    running_runs: list[Any] = []
    failed_runs: list[Any] = []
    success_runs: list[Any] = []
    other_runs: list[tuple[Any, str | None]] = []

    started_at: datetime | None = None
    started_utc: datetime | None = None
    completed_at: datetime | None = None
    completed_utc: datetime | None = None

    for row in deduped:
        row_started = getattr(row, "started_at", None)
        row_started_utc = parse_pr_datetime(row_started)
        if row_started_utc is not None and (started_utc is None or row_started_utc < started_utc):
            started_utc = row_started_utc
            started_at = row_started if isinstance(row_started, datetime) else row_started_utc

        row_completed = getattr(row, "completed_at", None)
        row_completed_utc = parse_pr_datetime(row_completed)
        if row_completed_utc is not None and (completed_utc is None or row_completed_utc > completed_utc):
            completed_utc = row_completed_utc
            completed_at = row_completed if isinstance(row_completed, datetime) else row_completed_utc

        status_val = str(getattr(row, "status", None) or "").strip().lower()
        conclusion_val = str(getattr(row, "conclusion", None) or "").strip().lower() or None

        if status_val in CI_RUNNING_STATUSES:
            running_runs.append(row)
        elif (status_val == "completed" and conclusion_val in CI_FAILED_STATUSES) or (
            status_val in CI_FAILED_STATUSES
        ):
            failed_runs.append(row)
        elif status_val == "completed" and conclusion_val == "success":
            success_runs.append(row)
        else:
            effective = conclusion_val if status_val == "completed" else (status_val or conclusion_val)
            other_runs.append((row, effective))

    if running_runs:
        ci_status: str | None = "in_progress"
        representative = running_runs[0]
    elif failed_runs:
        ci_status = "failure"
        representative = failed_runs[0]
    elif success_runs:
        ci_status = "success"
        representative = success_runs[0]
    else:
        representative, ci_status = other_runs[0]

    run_id = getattr(representative, "run_id", None)
    return (ci_status, run_id, started_at, completed_at)


def aggregate_github_checks(
    check_runs: Sequence[dict[str, Any]] | None,
    commit_statuses: Sequence[dict[str, Any]] | None = None,
) -> tuple[str | None, int | None, datetime | None, datetime | None]:
    """Aggregate GitHub Check Runs and Commit Statuses, deduplicating re-runs per check name/context."""
    latest_checks: dict[str, tuple[tuple[float, float, int, int], dict[str, Any]]] = {}
    for idx, run in enumerate(check_runs or ()):
        if not isinstance(run, dict):
            continue
        name = str(run.get("name") or "").strip()
        key = f"check:{name.lower()}" if name else f"check:__unnamed_{idx}"
        run_started = parse_pr_datetime(run.get("started_at"))
        run_completed = parse_pr_datetime(run.get("completed_at"))
        started_ts = run_started.timestamp() if run_started else float("-inf")
        completed_ts = run_completed.timestamp() if run_completed else float("-inf")
        activity_ts = max(started_ts, completed_ts)
        sort_key = (activity_ts, started_ts, _coerce_int(run.get("id")) or 0, idx)
        prev = latest_checks.get(key)
        if prev is None or sort_key > prev[0]:
            latest_checks[key] = (sort_key, run)

    latest_statuses: dict[str, tuple[tuple[float, float, int, int], dict[str, Any]]] = {}
    for idx, status_item in enumerate(commit_statuses or ()):
        if not isinstance(status_item, dict):
            continue
        context = str(status_item.get("context") or "").strip()
        key = f"status:{context.lower()}" if context else f"status:__unnamed_{idx}"
        st_created = parse_pr_datetime(status_item.get("created_at"))
        st_updated = parse_pr_datetime(status_item.get("updated_at"))
        created_ts = st_created.timestamp() if st_created else float("-inf")
        updated_ts = st_updated.timestamp() if st_updated else float("-inf")
        activity_ts = max(created_ts, updated_ts)
        sort_key = (activity_ts, created_ts, _coerce_int(status_item.get("id")) or 0, idx)
        prev = latest_statuses.get(key)
        if prev is None or sort_key > prev[0]:
            latest_statuses[key] = (sort_key, status_item)

    if not latest_checks and not latest_statuses:
        return (None, None, None, None)

    running_run_ids: list[int | None] = []
    failed_run_ids: list[int | None] = []
    success_run_ids: list[int | None] = []
    all_run_ids: list[int | None] = []

    started_at: datetime | None = None
    completed_at: datetime | None = None

    for _, run in sorted(latest_checks.values(), key=lambda item: item[0], reverse=True):
        run_started = parse_pr_datetime(run.get("started_at"))
        run_completed = parse_pr_datetime(run.get("completed_at"))
        if run_started and (started_at is None or run_started < started_at):
            started_at = run_started
        if run_completed and (completed_at is None or run_completed > completed_at):
            completed_at = run_completed

        run_id = (
            _coerce_int(run.get("run_id"))
            or extract_actions_run_id(run.get("details_url"))
            or extract_actions_run_id(run.get("html_url"))
        )
        all_run_ids.append(run_id)

        status_val = str(run.get("status") or "").strip().lower()
        conclusion_val = str(run.get("conclusion") or "").strip().lower() or None
        if status_val in CI_RUNNING_STATUSES:
            running_run_ids.append(run_id)
        elif (status_val == "completed" and conclusion_val in CI_FAILED_STATUSES) or (
            status_val in CI_FAILED_STATUSES
        ):
            failed_run_ids.append(run_id)
        elif status_val == "completed" and conclusion_val == "success":
            success_run_ids.append(run_id)

    for _, st in sorted(latest_statuses.values(), key=lambda item: item[0], reverse=True):
        st_created = parse_pr_datetime(st.get("created_at"))
        st_updated = parse_pr_datetime(st.get("updated_at"))
        state_val = str(st.get("state") or "").strip().lower()
        if st_created and (started_at is None or st_created < started_at):
            started_at = st_created
        if state_val != "pending" and st_updated and (completed_at is None or st_updated > completed_at):
            completed_at = st_updated

        run_id = extract_actions_run_id(st.get("target_url"))
        all_run_ids.append(run_id)
        if state_val == "pending":
            running_run_ids.append(run_id)
        elif state_val in ("failure", "error"):
            failed_run_ids.append(run_id)
        elif state_val == "success":
            success_run_ids.append(run_id)

    def _first_run_id(primary: list[int | None]) -> int | None:
        for candidate in primary:
            if candidate is not None:
                return candidate
        for candidate in all_run_ids:
            if candidate is not None:
                return candidate
        return None

    if running_run_ids:
        return ("in_progress", _first_run_id(running_run_ids), started_at, completed_at)
    if failed_run_ids:
        return ("failure", _first_run_id(failed_run_ids), started_at, completed_at)
    if success_run_ids:
        return ("success", _first_run_id(success_run_ids), started_at, completed_at)
    return (None, None, started_at, completed_at)
