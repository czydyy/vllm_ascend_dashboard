"""Helpers for handling GitHub workflow re-runs.

GitHub keeps the same workflow ``run_id`` when a run is re-run, but the jobs
returned by the API belong to different ``run_attempt`` values.

Core baseline invariant:
- Attempt 1 (the earliest executed attempt of a job) is the baseline.
- Subsequent attempts of the same job can overwrite a non-success baseline when
  a later attempt succeeds (``conclusion == "success"``), or upgrade an earlier
  ``cancelled`` attempt when a later attempt finishes with an actionable failure
  (``failure`` / ``timed_out`` / ``startup_failure``).
- Later failures, timeouts, or cancellations never overwrite an earlier success
  or an earlier actionable failure, and later cancellations never overwrite an
  earlier cancellation.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

_NON_EXECUTED_CONCLUSIONS = frozenset({"", "skipped", "neutral"})
_ACTIONABLE_FAILURE_CONCLUSIONS = frozenset({"failure", "timed_out", "startup_failure"})
_IN_PROGRESS_STATUSES = frozenset({"queued", "in_progress", "waiting", "pending"})


def extract_run_attempt(payload: str | dict[str, Any] | None) -> int | None:
    """Return the GitHub ``run_attempt`` in a stored API payload."""

    if payload is None:
        return None
    value: Any = payload
    if isinstance(payload, str):
        try:
            value = json.loads(payload)
        except (TypeError, ValueError):
            return None
    if not isinstance(value, dict):
        return None
    attempt = value.get("run_attempt")
    try:
        return int(attempt) if attempt is not None else None
    except (TypeError, ValueError):
        return None


def is_current_run_attempt(
    job_payload: str | dict[str, Any] | None,
    current_attempt: int | None,
) -> bool:
    """Whether a job belongs to the current workflow attempt.

    Unknown values are retained for backwards compatibility with rows written
    before ``run_attempt`` was persisted. If the workflow attempt itself is
    unknown, no filtering is possible and every job is retained.
    """

    if current_attempt is None:
        return True
    job_attempt = extract_run_attempt(job_payload)
    return job_attempt is None or job_attempt == current_attempt


def _is_attr_unloaded(obj: Any, attr: str) -> bool:
    state = getattr(obj, "_sa_instance_state", None)
    return state is not None and attr in state.unloaded


def _job_payload(job: Any) -> str | dict[str, Any] | None:
    if isinstance(job, dict):
        return job.get("data")
    if _is_attr_unloaded(job, "data"):
        return None
    return getattr(job, "data", None)


def _job_name(job: Any) -> str:
    if isinstance(job, dict):
        raw = job.get("job_name") or job.get("name")
    else:
        raw = getattr(job, "job_name", None) or getattr(job, "name", None)
    return str(raw or "").strip()


def _job_id_optional(job: Any) -> int | None:
    if isinstance(job, dict):
        raw = job.get("job_id") if job.get("job_id") is not None else job.get("id")
    else:
        raw = getattr(job, "job_id", None)
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _job_run_id_optional(job: Any) -> int | None:
    if isinstance(job, dict):
        raw = job.get("run_id")
    else:
        raw = getattr(job, "run_id", None)
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _job_status(job: Any) -> str:
    raw = job.get("status") if isinstance(job, dict) else getattr(job, "status", None)
    return str(raw or "").strip().lower()


def _job_conclusion(job: Any) -> str:
    raw = job.get("conclusion") if isinstance(job, dict) else getattr(job, "conclusion", None)
    return str(raw or "").strip().lower()


def _job_attempt(job: Any, job_attempts: dict[int, int | None] | None) -> int | None:
    jid = _job_id_optional(job)
    if job_attempts is not None and jid is not None and jid in job_attempts:
        return job_attempts[jid]
    if isinstance(job, dict) and job.get("run_attempt") is not None:
        try:
            return int(job["run_attempt"])
        except (TypeError, ValueError):
            pass
    if not isinstance(job, dict) and hasattr(job, "job_run_attempt"):
        raw = getattr(job, "job_run_attempt", None)
        if raw is not None:
            try:
                return int(str(raw).strip().strip('"'))
            except (TypeError, ValueError):
                pass
    return extract_run_attempt(_job_payload(job))


def _job_timestamp(job: Any) -> datetime:
    for field in ("completed_at", "started_at"):
        val = job.get(field) if isinstance(job, dict) else getattr(job, field, None)
        if isinstance(val, datetime):
            if val.tzinfo is not None:
                return val.astimezone(UTC).replace(tzinfo=None)
            return val
    return datetime.min


def _job_order_key(
    job: Any,
    job_attempts: dict[int, int | None] | None,
) -> tuple[bool, int, datetime, int]:
    attempt = _job_attempt(job, job_attempts)
    return (
        attempt is None,
        attempt or 0,
        _job_timestamp(job),
        _job_id_optional(job) or 0,
    )


def filter_current_run_attempt(
    jobs: Iterable[Any],
    current_attempt: int | None,
) -> list[Any]:
    """Filter jobs to the final GitHub workflow attempt.

    If no payload has a matching attempt (for example, a legacy/mock response),
    return the original list instead of accidentally hiding all jobs.
    """

    jobs_list = list(jobs)
    if current_attempt is None:
        return jobs_list

    matching = [
        job for job in jobs_list if extract_run_attempt(_job_payload(job)) == current_attempt
    ]
    unknown = [job for job in jobs_list if extract_run_attempt(_job_payload(job)) is None]
    return matching + unknown if matching else jobs_list


def resolve_effective_run_jobs(
    jobs: Iterable[Any],
    *,
    job_attempts: dict[int, int | None] | None = None,
    prefer_in_progress: bool = False,
) -> list[Any]:
    """Resolve one effective job per logical ``job_name`` within a single workflow run.

    Attempt 1 (the earliest executed attempt) is the baseline. Subsequent
    attempts can overwrite a non-success baseline when a later attempt succeeds
    (``conclusion == "success"``), or upgrade a ``cancelled`` baseline when a
    later attempt produces an actionable failure (``failure`` / ``timed_out`` /
    ``startup_failure``). Later failures, timeouts, or cancellations never
    overwrite an earlier success or an earlier actionable failure.
    """
    ordered_keys: list[str] = []
    grouped: dict[str, list[Any]] = {}
    unnamed: list[Any] = []

    for job in jobs:
        name = _job_name(job)
        if not name:
            unnamed.append(job)
            continue
        if name not in grouped:
            ordered_keys.append(name)
            grouped[name] = [job]
        else:
            grouped[name].append(job)

    resolved: list[Any] = []
    for name in ordered_keys:
        group = grouped[name]
        if len(group) == 1:
            resolved.append(group[0])
            continue

        ordered = sorted(group, key=lambda item: _job_order_key(item, job_attempts))

        # 1) Attempt 1 success OR any later rerun success always wins.
        succeeded = next(
            (
                item
                for item in ordered
                if _job_conclusion(item) == "success"
                and _job_status(item) in ("", "completed")
            ),
            None,
        )
        if succeeded is not None:
            resolved.append(succeeded)
            continue

        # 2) Live-view option while a rerun is actively running: surface the
        #    in-progress attempt until it finishes; once it completes without
        #    success, steps 3-4 preserve the baseline.
        latest = ordered[-1]
        if (
            prefer_in_progress
            and _job_status(latest) in _IN_PROGRESS_STATUSES
            and not _job_conclusion(latest)
        ):
            resolved.append(latest)
            continue

        # 3) Earliest actionable failure (failure/timed_out/startup_failure)
        #    takes precedence over an earlier cancelled attempt so real rerun
        #    failures are surfaced instead of staying stuck on 'cancelled',
        #    while preserving the earliest actionable failure across later reruns.
        baseline_actionable = next(
            (item for item in ordered if _job_conclusion(item) in _ACTIONABLE_FAILURE_CONCLUSIONS),
            None,
        )
        if baseline_actionable is not None:
            resolved.append(baseline_actionable)
            continue

        # 4) Otherwise the earliest actually-executed attempt (e.g. Attempt 1 cancelled).
        baseline_executed = next(
            (item for item in ordered if _job_conclusion(item) not in _NON_EXECUTED_CONCLUSIONS),
            None,
        )
        if baseline_executed is not None:
            resolved.append(baseline_executed)
            continue

        # 5) No executed attempt (e.g. only skipped/neutral or still queued).
        if any(_job_status(item) in _IN_PROGRESS_STATUSES for item in ordered):
            resolved.append(latest)
        else:
            resolved.append(ordered[0])

    if unnamed:
        resolved.extend(unnamed)
    return resolved


def resolve_effective_jobs_by_run(
    jobs: Iterable[Any],
    *,
    attempt_by_run: dict[int, int | None] | None = None,
    job_attempts: dict[int, int | None] | None = None,
    run_status_by_id: dict[int, str | None] | None = None,
) -> list[Any]:
    """Resolve effective jobs across one or more workflow runs.

    Runs known to be single-attempt (``attempt <= 1``) are preserved verbatim;
    multi-attempt runs (or runs with unknown attempt counts) are collapsed per
    ``(run_id, job_name)`` via :func:`resolve_effective_run_jobs`.
    """
    run_order: list[int | None] = []
    by_run: dict[int | None, list[Any]] = {}
    for job in jobs:
        rid = _job_run_id_optional(job)
        if rid not in by_run:
            run_order.append(rid)
            by_run[rid] = [job]
        else:
            by_run[rid].append(job)

    resolved: list[Any] = []
    for rid in run_order:
        run_jobs = by_run[rid]
        if rid is None:
            resolved.extend(run_jobs)
            continue
        run_attempt = attempt_by_run.get(rid) if attempt_by_run is not None else None
        if attempt_by_run is not None and run_attempt is not None and run_attempt <= 1:
            resolved.extend(run_jobs)
            continue
        run_status = (run_status_by_id.get(rid) or "").strip().lower() if run_status_by_id else ""
        prefer_in_progress = bool(run_status and run_status != "completed")
        resolved.extend(
            resolve_effective_run_jobs(
                run_jobs,
                job_attempts=job_attempts,
                prefer_in_progress=prefer_in_progress,
            )
        )
    return resolved
