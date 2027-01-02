"""Unified CI run live-refresh, rule pre-filtering, and realtime failure-tracking sync (Option B)."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import re
import time
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from infrastructure.clients.github_client import GitHubClient
from infrastructure.core.config import settings
from infrastructure.persistence.models import (
    CIJob,
    CIResult,
    DailyFailureRecord,
    NightlyTestCase,
)
from infrastructure.persistence.run_attempts import (
    extract_run_attempt,
    resolve_effective_run_jobs,
)
from reporting.ci_daily_report_builder import _parse_model_and_yaml
from services.ci_workflow_watch import (
    WorkflowWatchConfigSchema,
    WorkflowWatchRuleSchema,
    _eval_rule_group,
    _eval_rule_item,
    effective_rule_groups,
    get_watch_config,
    load_or_fetch_run_inputs,
    normalize_hyphen_release_branch,
    pick_sample_job_id,
    resolve_branch_alias_for_matched_rules,
    resolve_stats_for_matched_rules,
    resolve_tracking_for_matched_rules,
    rule_matches_branch,
    rule_matches_workflow,
    rules_need_inputs,
)
from tooling.model_fo_mapping import (
    load_model_fo_and_pl_mappings,
    lookup_case_model_fo,
    lookup_case_pl,
)

logger = logging.getLogger(__name__)

BEIJING_TZ = timezone(timedelta(hours=8))
ACTIONABLE_FAILURE_CONCLUSIONS = frozenset({"failure", "timed_out", "startup_failure"})
FAILED_JOB_CONCLUSIONS = ("failure", "timed_out", "startup_failure", "cancelled")
RERUN_SUCCESS_NOTE = "重跑成功"
CANCELLED_JOB_NOTE = "用例被cancel"
CANCELLED_JOB_CATEGORY = "workflow执行问题"
_INFRA_JOB_RE = re.compile(
    r"^(build image|remove node taints|setup|prepare|cleanup|notify|summary|report)",
    re.IGNORECASE,
)

_active_refresh_lock = asyncio.Lock()
_last_active_refresh_ts: float = 0.0
_last_active_refresh_result: dict[str, Any] = {
    "checked": 0,
    "updated": 0,
    "skipped": 0,
    "failures_inserted": 0,
    "failures_deleted": 0,
    "throttled": False,
}


def parse_repo_owner_name(repository: str | None) -> tuple[str, str]:
    raw = (repository or "").strip()
    if "/" in raw:
        owner, _, repo = raw.partition("/")
        if owner.strip() and repo.strip():
            return owner.strip(), repo.strip()
    return settings.GITHUB_OWNER, settings.GITHUB_REPO


def is_run_succeeded(status: str | None, conclusion: str | None) -> bool:
    """Completed + success runs never need re-fetching from GitHub."""
    return (status or "").lower() == "completed" and (conclusion or "").lower() == "success"


def _parse_iso_dt(value: Any) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.astimezone(UTC).replace(tzinfo=None)
    except ValueError:
        return None


def _parse_run_payload(run_data: Any) -> dict[str, Any]:
    if isinstance(run_data, dict):
        return run_data
    if isinstance(run_data, str) and run_data.strip():
        try:
            parsed = json.loads(run_data)
            if isinstance(parsed, dict):
                return parsed
        except (TypeError, ValueError):
            pass
    return {}


def stamp_initial_completed_at(
    run_payload: dict[str, Any],
    prev_payload: Any = None,
) -> dict[str, Any]:
    """Preserve dashboard_evidence and lock attempt-1 completion timestamp so reruns never shift archive dates."""
    merged = dict(run_payload)
    prev = _parse_run_payload(prev_payload)
    prev_evidence = prev.get("dashboard_evidence")
    evidence: dict[str, Any] = dict(prev_evidence) if isinstance(prev_evidence, dict) else {}
    cur_evidence = merged.get("dashboard_evidence")
    if isinstance(cur_evidence, dict):
        for k, v in cur_evidence.items():
            if k not in evidence or evidence[k] is None:
                evidence[k] = v

    attempt = extract_run_attempt(merged)
    is_initial_attempt = attempt is None or attempt <= 1
    if (
        is_initial_attempt
        and not evidence.get("initial_completed_at")
        and str(merged.get("status") or "").lower() == "completed"
    ):
        ts = merged.get("updated_at") or merged.get("completed_at")
        if isinstance(ts, str) and ts.strip():
            evidence["initial_completed_at"] = ts.strip()

    if evidence:
        merged["dashboard_evidence"] = evidence
    return merged


def stamp_renamed_branch(
    run_payload: dict[str, Any],
    renamed_branch: str | None,
) -> dict[str, Any]:
    """Persist or clear collection-side resolved branch alias in `dashboard_evidence`."""
    merged = dict(run_payload)
    cur_evidence = merged.get("dashboard_evidence")
    evidence: dict[str, Any] = dict(cur_evidence) if isinstance(cur_evidence, dict) else {}
    cleaned = (normalize_hyphen_release_branch(renamed_branch) or "")[:100]
    if cleaned:
        evidence["renamed_branch"] = cleaned
    else:
        evidence.pop("renamed_branch", None)
    if evidence:
        merged["dashboard_evidence"] = evidence
    else:
        merged.pop("dashboard_evidence", None)
    return merged


def extract_renamed_branch(run_data: Any) -> str | None:
    """Read collection-side resolved branch alias from `CIResult.data`."""
    payload = _parse_run_payload(run_data)
    evidence = payload.get("dashboard_evidence")
    if isinstance(evidence, dict):
        raw = evidence.get("renamed_branch")
        if isinstance(raw, str) and raw.strip():
            return normalize_hyphen_release_branch(raw)
    return None


def resolve_run_archive_timestamp(
    run_data: Any,
    completed_at: datetime | None,
    started_at: datetime | None,
) -> datetime | None:
    """Resolve the canonical timestamp used to determine a run's reporting date (Option B, rerun-safe)."""
    payload = _parse_run_payload(run_data)
    evidence = payload.get("dashboard_evidence")
    if isinstance(evidence, dict):
        locked = _parse_iso_dt(evidence.get("initial_completed_at"))
        if locked is not None:
            return locked

    attempt = extract_run_attempt(payload)
    if attempt is not None and attempt > 1:
        # Run was rerun after initial attempt without a locked timestamp; prefer original created_at over rerun updated_at.
        created = _parse_iso_dt(payload.get("created_at"))
        if created is not None:
            return created

    return completed_at or started_at


def _calc_duration(started_at: datetime | None, completed_at: datetime | None) -> int | None:
    if started_at and completed_at:
        seconds = int((completed_at - started_at).total_seconds())
        return max(0, seconds)
    return None


def infer_hardware_from_workflow(workflow_file: str, display_name: str | None = None) -> str:
    text = f"{workflow_file} {display_name or ''}".lower()
    if "560t" in text:
        return "A3"
    if "a5" in text:
        return "A5"
    if "a3" in text:
        return "A3"
    if "a2" in text:
        return "A2"
    if "310p" in text:
        return "310P"
    return "unknown"


def rule_could_match_without_inputs(
    rule: WorkflowWatchRuleSchema,
    *,
    workflow_name: str,
    display_name: str,
    workflow_path: str | None,
    head_branch: str | None,
    event: str | None,
) -> bool:
    """Fast pre-filter assuming unknown `input.*` items might pass; rejects obvious non-matches before log fetches."""
    if not rule.enabled:
        return False
    if not rule_matches_workflow(
        rule,
        workflow_name=workflow_name,
        display_name=display_name,
        workflow_path=workflow_path,
    ):
        return False
    if not rule_matches_branch(rule.workflowBranch, head_branch):
        return False

    groups = effective_rule_groups(rule)
    if not groups:
        return True

    def _group_possible(group) -> bool:
        results: list[bool] = []
        for item in group.conditions:
            if item.field == "input":
                results.append(True)
            else:
                results.append(
                    _eval_rule_item(
                        item,
                        head_branch=head_branch,
                        event=event,
                        inputs_map={},
                        run_name=display_name,
                    )
                )
        return any(results) if group.logic == "OR" else all(results)

    group_possible = [_group_possible(g) for g in groups]
    return all(group_possible) if rule.groupLogic == "AND" else any(group_possible)


def match_watch_rules_for_run(
    config: WorkflowWatchConfigSchema,
    *,
    workflow_name: str,
    display_name: str,
    workflow_path: str | None,
    head_branch: str | None,
    event: str | None,
    inputs: dict[str, str] | None,
) -> list[WorkflowWatchRuleSchema]:
    """Return every enabled watch rule that matches this run (always evaluates enabled rules)."""
    inputs_map = inputs
    matched_rules: list[WorkflowWatchRuleSchema] = []
    for rule in config.rules:
        if not rule.enabled:
            continue
        if not rule_matches_workflow(
            rule,
            workflow_name=workflow_name,
            display_name=display_name,
            workflow_path=workflow_path,
        ):
            continue
        if not rule_matches_branch(rule.workflowBranch, head_branch):
            continue
        groups = effective_rule_groups(rule)
        if not groups:
            matched_rules.append(rule)
            continue
        group_results = [
            _eval_rule_group(
                group,
                head_branch=head_branch,
                event=event,
                inputs_map=inputs_map,
                run_name=display_name,
            )
            for group in groups
        ]
        matched = all(group_results) if rule.groupLogic == "AND" else any(group_results)
        if matched:
            matched_rules.append(rule)
    return matched_rules


def _to_beijing_date(dt: datetime | None) -> date | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(BEIJING_TZ).date()


def _extract_case_name_from_job(job_name: str) -> str | None:
    """Extract the case/model name from a GitHub matrix job name.

    Examples:
    - 'single-node (main, MiniMax-M3-BF16-A3, linux-aarch64-..., MiniMax-M3-BF16-A3.yaml, ...) / MiniMax-M3-BF16-A3'
      -> 'MiniMax-M3-BF16-A3'
    - 'multi-node (main, GLM-5.3-Flash-W8A8-A3-ALL-COMBINED, 2)'
      -> 'GLM-5.3-Flash-W8A8-A3-ALL-COMBINED'
    """
    raw = (job_name or "").strip()
    if not raw:
        return None
    paren_match = re.search(r"\(([^()]+)\)", raw)
    if not paren_match and "(" in raw:
        after_paren = raw.split("(", 1)[1]
        before_slash = after_paren.split(" / ", 1)[0]
        parts = [p.strip() for p in before_slash.split(",") if p.strip()]
        if len(parts) >= 2:
            return parts[1]
    elif paren_match:
        parts = [p.strip() for p in paren_match.group(1).split(",") if p.strip()]
        if len(parts) >= 2:
            return parts[1]
        if len(parts) == 1:
            return parts[0]
    if " / " in raw:
        tail = raw.rsplit(" / ", 1)[-1].strip()
        if tail:
            return tail
    return None


def _extract_yaml_from_job(job_name: str) -> str | None:
    m = re.search(r"([A-Za-z0-9_.\-/]+\.ya?ml)\b", job_name or "", re.IGNORECASE)
    return m.group(1).strip() if m else None


def _source_branch_for_job(job: CIJob, run_branch: str | None) -> str:
    del job
    return normalize_hyphen_release_branch(run_branch) or "main"


def _is_test_job_candidate(job_name: str, has_snapshot: bool) -> bool:
    if has_snapshot:
        return True
    name = (job_name or "").strip()
    if not name or _INFRA_JOB_RE.match(name):
        return False
    return "(" in name or "/" in name


def mark_rerun_succeeded_note(existing_notes: str | None) -> str:
    """Fill or append '重跑成功' into progress notes idempotently without losing manual notes.

    If progress only holds the auto-filled cancelled note ('用例被cancel'), replace it
    cleanly with '重跑成功'.
    """
    cleaned = (existing_notes or "").strip()
    if not cleaned or cleaned == CANCELLED_JOB_NOTE:
        return RERUN_SUCCESS_NOTE
    if RERUN_SUCCESS_NOTE in cleaned:
        return cleaned
    return f"{cleaned}；{RERUN_SUCCESS_NOTE}"


def apply_cancelled_failure_defaults(
    record: Any,
    *,
    conclusion: str | None,
    prev_conclusion: str | None = None,
) -> bool:
    """Apply or clear auto-filled defaults for cancelled jobs without overwriting manual edits."""
    is_cancelled = (conclusion or "").strip().lower() == "cancelled"
    prev_norm = (prev_conclusion or "").strip().lower()
    was_cancelled = prev_norm == "cancelled"
    if is_cancelled and prev_norm in ACTIONABLE_FAILURE_CONCLUSIONS:
        return False
    has_manual_edit = bool((getattr(record, "updated_by", None) or "").strip())
    if has_manual_edit:
        return False

    changed = False
    if is_cancelled:
        if getattr(record, "is_ci_issue", None) is None:
            record.is_ci_issue = True
            changed = True
        if not (getattr(record, "problem_category", None) or "").strip():
            record.problem_category = CANCELLED_JOB_CATEGORY
            changed = True
        if not (getattr(record, "notes", None) or "").strip():
            record.notes = CANCELLED_JOB_NOTE
            changed = True
    elif was_cancelled:
        if getattr(record, "is_ci_issue", None) is True:
            record.is_ci_issue = None
            changed = True
        if (getattr(record, "problem_category", None) or "").strip() == CANCELLED_JOB_CATEGORY:
            record.problem_category = None
            changed = True
        if (getattr(record, "notes", None) or "").strip() == CANCELLED_JOB_NOTE:
            record.notes = None
            changed = True
    return changed


async def sync_run_failure_records(
    db: AsyncSession,
    run: CIResult,
    jobs: list[CIJob],
    *,
    track_failures: bool,
    repository: str,
    track_branch: str | None = None,
    materialized_job_ids: set[int] | None = None,
) -> dict[str, int]:
    """Option B realtime failure sync with Attempt-1 baseline semantics.

    Attempt 1 (the earliest executed attempt of each job) is the baseline.
    Subsequent reruns can overwrite failures with ``success`` (marking
    ``重跑成功`` in progress notes), or within the same ``run_id`` upgrade an
    earlier ``cancelled`` attempt to an actionable failure (``failure`` /
    ``timed_out`` / ``startup_failure``). A later failure, timeout, or
    cancellation never overwrites an earlier success or an earlier actionable
    failure baseline record.
    """
    if not track_failures or getattr(run, "deleted_at", None) is not None:
        return {"inserted": 0, "updated": 0, "deleted": 0}

    # If the entire run succeeded (e.g. after re-run), keep tracked failure rows and fill '重跑成功' in progress (notes).
    if is_run_succeeded(run.status, run.conclusion):
        existing_rows = (
            await db.execute(
                select(DailyFailureRecord).where(
                    DailyFailureRecord.run_id == run.run_id,
                    DailyFailureRecord.deleted_at.is_(None),
                )
            )
        ).scalars().all()
        updated = 0
        for row in existing_rows:
            next_notes = mark_rerun_succeeded_note(row.notes)
            if next_notes != row.notes:
                row.notes = next_notes
                updated += 1
        return {"inserted": 0, "updated": updated, "deleted": 0}

    if not jobs:
        return {"inserted": 0, "updated": 0, "deleted": 0}

    effective_jobs = resolve_effective_run_jobs(jobs)
    succeeded_names = {
        job.job_name
        for job in effective_jobs
        if (job.status or "").lower() == "completed" and (job.conclusion or "").lower() == "success"
    }

    updated = 0
    if succeeded_names:
        succeeded_rows = (
            await db.execute(
                select(DailyFailureRecord).where(
                    DailyFailureRecord.run_id == run.run_id,
                    DailyFailureRecord.job_name.in_(list(succeeded_names)),
                    DailyFailureRecord.deleted_at.is_(None),
                )
            )
        ).scalars().all()
        for row in succeeded_rows:
            next_notes = mark_rerun_succeeded_note(row.notes)
            if next_notes != row.notes:
                row.notes = next_notes
                updated += 1

    run_attempt = extract_run_attempt(run.data)
    failed_jobs = [
        job
        for job in effective_jobs
        if (job.status or "").lower() == "completed"
        and (job.conclusion or "").lower() in FAILED_JOB_CONCLUSIONS
    ]

    if not failed_jobs:
        return {"inserted": 0, "updated": updated, "deleted": 0}

    raw_hw = (run.workflow_name or "").strip()
    if raw_hw.lower().startswith("nightly-"):
        raw_hw = raw_hw[len("nightly-") :].strip()
    snap_rows = (await db.execute(select(NightlyTestCase))).scalars().all()
    snap_by_branch_hw_job: dict[tuple[str, str, str], NightlyTestCase] = {}
    snap_by_branch_job: dict[tuple[str, str], NightlyTestCase] = {}
    snap_by_job: dict[str, NightlyTestCase] = {}
    for snap in snap_rows:
        snap_by_branch_hw_job[(snap.source_branch, snap.hardware, snap.job_name)] = snap
        snap_by_branch_job.setdefault((snap.source_branch, snap.job_name), snap)
        snap_by_job.setdefault(snap.job_name, snap)
    fo_map, pl_map = await load_model_fo_and_pl_mappings(db)

    existing_rows = (
        await db.execute(
            select(DailyFailureRecord).where(
                or_(
                    DailyFailureRecord.run_id == run.run_id,
                    DailyFailureRecord.job_id.in_([j.job_id for j in failed_jobs if j.job_id]),
                )
            )
        )
    ).scalars().all()
    existing_by_job_id = {r.job_id: r for r in existing_rows if r.job_id is not None}
    existing_by_run_job = {(r.run_id, r.workflow_name, r.job_name): r for r in existing_rows}

    inserted = 0
    owner, repo = parse_repo_owner_name(repository)
    is_rerun_attempt = run_attempt is not None and run_attempt > 1
    existing_run_dates = [
        r.report_date for r in existing_rows if r.run_id == run.run_id and r.report_date is not None
    ]
    locked_run_date = min(existing_run_dates) if (is_rerun_attempt and existing_run_dates) else None
    batch_ts = resolve_run_archive_timestamp(run.data, run.completed_at, run.started_at)

    for job in failed_jobs:
        actual_branch = _source_branch_for_job(job, run.branch)
        branch = (track_branch or "").strip() or actual_branch
        case_name = _extract_case_name_from_job(job.job_name)
        snapshot = (
            snap_by_branch_hw_job.get((actual_branch, raw_hw, job.job_name))
            or (snap_by_branch_hw_job.get((actual_branch, raw_hw, case_name)) if case_name else None)
            or snap_by_branch_job.get((actual_branch, job.job_name))
            or (snap_by_branch_job.get((actual_branch, case_name)) if case_name else None)
            or (snap_by_job.get(case_name) if case_name else None)
            or snap_by_job.get(job.job_name)
        )
        if not _is_test_job_candidate(job.job_name, snapshot is not None):
            continue

        report_date = locked_run_date or _to_beijing_date(batch_ts or job.completed_at or job.started_at)
        if report_date is None:
            continue

        github_url = f"https://github.com/{owner}/{repo}/actions/runs/{run.run_id}/job/{job.job_id}"
        parsed_model, _ = _parse_model_and_yaml(snapshot.test_model if snapshot else case_name or job.job_name)
        display_name = (snapshot.job_name if snapshot else None) or case_name or parsed_model or job.job_name
        test_model = (
            (snapshot.test_model if snapshot else None)
            or _extract_yaml_from_job(job.job_name)
            or case_name
            or parsed_model
        )
        case_fo_key = (snapshot.job_name if snapshot else None) or case_name or display_name
        model_fo = lookup_case_model_fo(fo_map, case_fo_key) or (snapshot.model_fo if snapshot else None)
        owner_group_pl = lookup_case_pl(pl_map, case_fo_key) or (
            getattr(snapshot, "pl", None) if snapshot else None
        )
        deployment_type = snapshot.deployment_type if snapshot else None

        existing = (
            existing_by_job_id.get(job.job_id)
            or existing_by_run_job.get((run.run_id, run.workflow_name, job.job_name))
        )

        if existing is not None:
            # Never resurrect or mutate a soft-deleted failure record during sync.
            if getattr(existing, "deleted_at", None) is not None:
                continue
            target_report_date = (
                report_date
                if (not is_rerun_attempt and existing.report_date != report_date)
                else existing.report_date
            )
            row_changed = False
            if target_report_date != existing.report_date or existing.source_branch != branch:
                existing.report_date = target_report_date
                existing.source_branch = branch
                row_changed = True
            prev_conclusion = existing.conclusion
            prev_conclusion_norm = (prev_conclusion or "").strip().lower()
            incoming_conclusion_norm = (job.conclusion or "").strip().lower()
            is_cancelled = incoming_conclusion_norm == "cancelled"
            previous_job_id = existing.job_id
            same_run = existing.run_id == run.run_id
            is_different_job = (
                previous_job_id is not None
                and job.job_id is not None
                and int(previous_job_id) != int(job.job_id)
            )
            # Attempt 1 is the baseline:
            # 1) Within the same run_id, an earlier cancelled attempt MAY upgrade
            #    to a real actionable failure (failure/timed_out/startup_failure)
            #    on rerun so engineers get the failure log and auto-analysis.
            # 2) Once an actionable failure is recorded, a different attempt's
            #    non-success job NEVER overwrites it (only rerun success marks
            #    「重跑成功」), and a later cancelled attempt never replaces an
            #    earlier cancelled attempt.
            is_cancelled_to_actionable_upgrade = (
                prev_conclusion_norm == "cancelled"
                and incoming_conclusion_norm in ACTIONABLE_FAILURE_CONCLUSIONS
            )
            preserve_existing = (
                (same_run and is_different_job and not is_cancelled_to_actionable_upgrade)
                or (is_cancelled and prev_conclusion_norm in ACTIONABLE_FAILURE_CONCLUSIONS)
                or (is_cancelled and prev_conclusion_norm == "cancelled" and is_different_job)
            )
            if not preserve_existing:
                new_hardware = job.hardware or run.hardware
                if (
                    existing.run_id != run.run_id
                    or existing.job_id != job.job_id
                    or existing.conclusion != job.conclusion
                    or existing.started_at != job.started_at
                    or existing.completed_at != job.completed_at
                    or existing.duration_seconds != job.duration_seconds
                    or existing.hardware != new_hardware
                    or existing.github_job_url != github_url
                ):
                    row_changed = True
                existing.run_id = run.run_id
                existing.job_id = job.job_id
                existing.conclusion = job.conclusion
                existing.started_at = job.started_at
                existing.completed_at = job.completed_at
                existing.duration_seconds = job.duration_seconds
                existing.hardware = new_hardware
                existing.github_job_url = github_url
                if previous_job_id is not None and previous_job_id != job.job_id:
                    existing_by_job_id.pop(previous_job_id, None)
                if job.job_id is not None:
                    existing_by_job_id[job.job_id] = existing
                if apply_cancelled_failure_defaults(
                    existing,
                    conclusion=job.conclusion,
                    prev_conclusion=prev_conclusion,
                ):
                    row_changed = True
            if (not existing.display_name or existing.display_name == existing.job_name) and display_name:
                if existing.display_name != display_name:
                    existing.display_name = display_name
                    row_changed = True
            if (not existing.test_model or existing.test_model == existing.job_name) and test_model:
                if existing.test_model != test_model:
                    existing.test_model = test_model
                    row_changed = True
            if model_fo or snapshot is not None:
                if existing.model_fo != model_fo:
                    existing.model_fo = model_fo
                    row_changed = True
            if owner_group_pl or snapshot is not None:
                if existing.owner_group_pl != owner_group_pl:
                    existing.owner_group_pl = owner_group_pl
                    row_changed = True
            if not existing.deployment_type and deployment_type:
                existing.deployment_type = deployment_type
                row_changed = True
            if (
                not preserve_existing
                and materialized_job_ids is not None
                and job.job_id is not None
                and not is_cancelled
                and RERUN_SUCCESS_NOTE not in (existing.notes or "")
                and (
                    previous_job_id != job.job_id
                    or prev_conclusion_norm == "cancelled"
                )
            ):
                materialized_job_ids.add(int(job.job_id))
            if row_changed:
                updated += 1
        else:
            is_cancelled = (job.conclusion or "").strip().lower() == "cancelled"
            record = DailyFailureRecord(
                report_date=report_date,
                source_branch=branch,
                workflow_name=run.workflow_name,
                job_name=job.job_name,
                run_id=run.run_id,
                job_id=job.job_id,
                conclusion=job.conclusion,
                started_at=job.started_at,
                completed_at=job.completed_at,
                duration_seconds=job.duration_seconds,
                hardware=job.hardware or run.hardware,
                display_name=display_name,
                test_model=test_model,
                model_fo=model_fo,
                owner_group_pl=owner_group_pl,
                deployment_type=deployment_type,
                is_ci_issue=True if is_cancelled else None,
                problem_category=CANCELLED_JOB_CATEGORY if is_cancelled else None,
                notes=CANCELLED_JOB_NOTE if is_cancelled else None,
                github_job_url=github_url,
            )
            db.add(record)
            existing_by_job_id[job.job_id] = record
            existing_by_run_job[(run.run_id, run.workflow_name, job.job_name)] = record
            if materialized_job_ids is not None and job.job_id is not None and not is_cancelled:
                materialized_job_ids.add(int(job.job_id))
            inserted += 1

    # 首次运行（非重跑）时统一同一个 run_id 下所有未删除记录的归档日期为完成日期（北京时间）；
    # 重跑（run_attempt > 1）时锁定原有日期，绝不因重跑时间跨天而偏移。
    run_report_date = None if is_rerun_attempt else _to_beijing_date(batch_ts)
    if run_report_date is not None:
        for row in existing_rows:
            if (
                getattr(row, "deleted_at", None) is not None
                or row.run_id != run.run_id
                or row.job_name in succeeded_names
            ):
                continue
            if row.report_date == run_report_date:
                continue
            row.report_date = run_report_date
            updated += 1

    return {"inserted": inserted, "updated": updated, "deleted": 0}


async def upsert_run_and_jobs_from_github(
    db: AsyncSession,
    run: CIResult,
    live_run: dict[str, Any],
    live_jobs: list[dict[str, Any]],
    *,
    repository: str,
    track_failures: bool,
    track_branch: str | None = None,
    renamed_branch: str | None = None,
) -> tuple[CIResult, list[CIJob], dict[str, int]]:
    """Persist live GitHub run + all jobs into CIResult/CIJob and sync failure records (Option B)."""
    run.status = str(live_run.get("status") or run.status or "unknown")
    run.conclusion = live_run.get("conclusion")
    if live_run.get("run_number") is not None:
        run.run_number = live_run.get("run_number")
    if live_run.get("event"):
        run.event = live_run.get("event")
    if live_run.get("head_branch"):
        run.branch = live_run.get("head_branch")
    if live_run.get("head_sha"):
        run.head_sha = live_run.get("head_sha")

    started_at = _parse_iso_dt(live_run.get("run_started_at") or live_run.get("created_at"))
    completed_at = _parse_iso_dt(live_run.get("updated_at") or live_run.get("completed_at"))
    if started_at is not None:
        run.started_at = started_at
    if completed_at is not None:
        run.completed_at = completed_at
    duration = _calc_duration(run.started_at, run.completed_at)
    if duration is not None:
        run.duration_seconds = duration

    merged_run_payload = stamp_initial_completed_at(live_run, run.data)
    effective_renamed = renamed_branch if renamed_branch is not None else track_branch
    merged_run_payload = stamp_renamed_branch(merged_run_payload, effective_renamed)
    run.data = json.dumps(merged_run_payload)

    existing_job_rows = (
        await db.execute(select(CIJob).where(CIJob.run_id == run.run_id))
    ).scalars().all()
    jobs_by_id = {j.job_id: j for j in existing_job_rows}

    for raw_job in live_jobs:
        job_id = raw_job.get("id")
        if not job_id:
            continue
        j_started = _parse_iso_dt(raw_job.get("started_at"))
        j_completed = _parse_iso_dt(raw_job.get("completed_at"))
        j_duration = _calc_duration(j_started, j_completed)
        labels_json = json.dumps(raw_job.get("labels") or [])
        steps_json = json.dumps(raw_job.get("steps") or [])
        raw_job_json = json.dumps(raw_job)

        existing_job = jobs_by_id.get(job_id)
        if existing_job is not None:
            existing_job.job_name = raw_job.get("name") or existing_job.job_name
            existing_job.status = raw_job.get("status") or existing_job.status
            existing_job.conclusion = raw_job.get("conclusion")
            if j_started is not None:
                existing_job.started_at = j_started
            if j_completed is not None:
                existing_job.completed_at = j_completed
            if j_duration is not None:
                existing_job.duration_seconds = j_duration
            if raw_job.get("runner_name"):
                existing_job.runner_name = raw_job.get("runner_name")
            existing_job.runner_labels = labels_json
            existing_job.steps_data = steps_json
            existing_job.data = raw_job_json
        else:
            new_job = CIJob(
                job_id=int(job_id),
                run_id=run.run_id,
                workflow_name=run.workflow_name,
                job_name=str(raw_job.get("name") or f"job-{job_id}"),
                status=raw_job.get("status"),
                conclusion=raw_job.get("conclusion"),
                started_at=j_started,
                completed_at=j_completed,
                duration_seconds=j_duration,
                hardware=run.hardware,
                runner_name=raw_job.get("runner_name"),
                runner_labels=labels_json,
                steps_data=steps_json,
                logs_url=raw_job.get("html_url"),
                data=raw_job_json,
            )
            db.add(new_job)
            jobs_by_id[int(job_id)] = new_job

    await db.flush()
    all_jobs = list(jobs_by_id.values())
    failure_sync = await sync_run_failure_records(
        db,
        run,
        all_jobs,
        track_failures=track_failures,
        repository=repository,
        track_branch=track_branch,
    )
    return run, all_jobs, failure_sync


def _resolve_tracking_for_run(
    watch_config: WorkflowWatchConfigSchema,
    run: CIResult,
    *,
    live_run: dict[str, Any] | None = None,
    inputs: dict[str, str] | None = None,
) -> tuple[bool, str | None]:
    if not watch_config.rules:
        return True, None
    raw_data: dict[str, Any] = {}
    if run.data:
        try:
            parsed = json.loads(run.data) if isinstance(run.data, str) else run.data
            if isinstance(parsed, dict):
                raw_data = parsed
        except Exception:  # noqa: BLE001
            raw_data = {}
    live_payload = live_run if isinstance(live_run, dict) else {}
    workflow_path = live_payload.get("path") or raw_data.get("path")
    display_name = str(live_payload.get("name") or raw_data.get("name") or run.workflow_name)
    head_branch = live_payload.get("head_branch") or run.branch
    event = live_payload.get("event") or run.event
    matched = match_watch_rules_for_run(
        watch_config,
        workflow_name=run.workflow_name,
        display_name=display_name,
        workflow_path=workflow_path,
        head_branch=head_branch,
        event=event,
        inputs=inputs,
    )
    if not matched:
        return False, None
    return resolve_tracking_for_matched_rules(
        matched,
        head_branch=head_branch,
        event=event,
        inputs=inputs,
        run_name=display_name,
    )


def _resolve_track_failures_for_run(
    watch_config: WorkflowWatchConfigSchema,
    run: CIResult,
    *,
    live_run: dict[str, Any] | None = None,
    inputs: dict[str, str] | None = None,
) -> bool:
    tracked, _ = _resolve_tracking_for_run(
        watch_config,
        run,
        live_run=live_run,
        inputs=inputs,
    )
    return tracked


async def resolve_tracked_branch_map_for_watch_config(
    db: AsyncSession,
    watch_config: WorkflowWatchConfigSchema,
    run_entries: list[dict[str, Any]],
    *,
    stats_only: bool = False,
) -> dict[int, str | None]:
    """Return ``{run_id: custom_branch_or_none}`` for every tracked run under ``watch_config``.

    Single source of truth shared by NightlyDataCollector failure materialization
    (``stats_only=False``) and CIDailyReportBuilder comprehensive statistics
    (``stats_only=True``, requiring both ``trackFailures=True`` and ``participateStats=True``).
    """
    active_rules = [rule for rule in watch_config.rules if rule.enabled]
    if not active_rules or not run_entries:
        return {}

    run_ids = [int(entry["run_id"]) for entry in run_entries if entry.get("run_id") is not None]
    inputs_cache: dict[int, Any] = {}
    if run_ids and rules_need_inputs(active_rules):
        inputs_cache = await load_or_fetch_run_inputs(
            db,
            watch_config.defaultRepository or "",
            {rid: {} for rid in run_ids},
            fetch_missing=False,
        )

    resolver = resolve_stats_for_matched_rules if stats_only else resolve_tracking_for_matched_rules
    tracked: dict[int, str | None] = {}
    for entry in run_entries:
        raw_rid = entry.get("run_id")
        if raw_rid is None:
            continue
        rid = int(raw_rid)
        cached = inputs_cache.get(rid)
        run_inputs = (
            cached.inputs_json
            if (cached and isinstance(cached.inputs_json, dict) and cached.inputs_json)
            else None
        )
        head_branch = entry.get("branch") or (cached.head_branch if cached else None)
        event = entry.get("event") or (cached.event if cached else None)
        entry_display_name = str(entry.get("display_name") or entry.get("workflow_name") or "")
        matched = match_watch_rules_for_run(
            watch_config,
            workflow_name=str(entry.get("workflow_name") or ""),
            display_name=entry_display_name,
            workflow_path=entry.get("workflow_path") or (cached.workflow_path if cached else None),
            head_branch=head_branch,
            event=event,
            inputs=run_inputs,
        )
        if not matched:
            continue
        is_selected, custom_branch = resolver(
            matched,
            head_branch=head_branch,
            event=event,
            inputs=run_inputs,
            run_name=entry_display_name,
        )
        if is_selected:
            tracked[rid] = custom_branch
    return tracked


async def resolve_tracked_run_ids_for_watch_config(
    db: AsyncSession,
    watch_config: WorkflowWatchConfigSchema,
    run_entries: list[dict[str, Any]],
    *,
    stats_only: bool = False,
) -> set[int]:
    """Return run_ids matching at least one enabled tracked (or stats-enabled) watch rule."""
    tracked_map = await resolve_tracked_branch_map_for_watch_config(
        db, watch_config, run_entries, stats_only=stats_only
    )
    return set(tracked_map.keys())


def _create_interactive_github_client(owner: str, repo: str) -> GitHubClient:
    """Create a fail-fast GitHubClient for interactive HTTP refresh (never sleeps 1h on rate limit)."""
    client = GitHubClient(owner=owner, repo=repo)
    client.RATE_LIMIT_WAIT_LOOPS = 0
    client.RATE_LIMIT_THRESHOLD = 5
    return client


async def refresh_single_run_from_github(
    db: AsyncSession,
    run_id: int,
    *,
    github_client: GitHubClient | None = None,
    fetch_inputs: bool = True,
) -> tuple[CIResult, list[CIJob], bool, dict[str, int]]:
    """Refresh one already-collected CIResult from GitHub; skips completed+success runs."""
    run = (await db.execute(select(CIResult).where(CIResult.run_id == run_id))).scalar_one_or_none()
    if run is None:
        raise LookupError(f"Run {run_id} 不存在")
    if getattr(run, "deleted_at", None) is not None:
        raise LookupError(f"Run {run_id} 已标记删除，请先在已删除记录中恢复后再刷新")

    if is_run_succeeded(run.status, run.conclusion):
        existing_jobs = list(
            (await db.execute(select(CIJob).where(CIJob.run_id == run.run_id))).scalars().all()
        )
        return run, existing_jobs, True, {"inserted": 0, "updated": 0, "deleted": 0}

    watch_config = await get_watch_config(db)
    owner, repo = parse_repo_owner_name(watch_config.defaultRepository or "")
    owns_client = github_client is None
    client = github_client or _create_interactive_github_client(owner=owner, repo=repo)
    try:
        live_run = await asyncio.wait_for(client.get_workflow_run(run_id), timeout=15.0)
        get_jobs_fn = client.get_job_list
        supports_filter = False
        try:
            sig_params = inspect.signature(get_jobs_fn).parameters
            supports_filter = "filter_mode" in sig_params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_params.values()
            )
        except (TypeError, ValueError):
            supports_filter = False
        if supports_filter and (extract_run_attempt(live_run) or 1) > 1:
            live_jobs = await asyncio.wait_for(
                get_jobs_fn(run_id, filter_mode="all"), timeout=15.0
            )
        else:
            live_jobs = await asyncio.wait_for(get_jobs_fn(run_id), timeout=15.0)
    finally:
        if owns_client:
            await client.close()

    raw_data: dict[str, Any] = {}
    if run.data:
        try:
            parsed = json.loads(run.data) if isinstance(run.data, str) else run.data
            if isinstance(parsed, dict):
                raw_data = parsed
        except Exception:  # noqa: BLE001
            raw_data = {}
    workflow_path = live_run.get("path") or raw_data.get("path")
    display_name = str(live_run.get("name") or raw_data.get("name") or run.workflow_name)
    head_branch = live_run.get("head_branch") or run.branch
    event = live_run.get("event") or run.event

    candidate_rules = [
        rule
        for rule in watch_config.rules
        if rule_could_match_without_inputs(
            rule,
            workflow_name=run.workflow_name,
            display_name=display_name,
            workflow_path=workflow_path,
            head_branch=head_branch,
            event=event,
        )
    ]
    need_inputs = rules_need_inputs(candidate_rules)
    sample_job_id = pick_sample_job_id(live_jobs)
    run_inputs: dict[str, str] | None = None
    if need_inputs or (fetch_inputs and sample_job_id is not None):
        try:
            cache_map = await load_or_fetch_run_inputs(
                db,
                f"{owner}/{repo}",
                {
                    run.run_id: {
                        "workflow_path": workflow_path,
                        "head_branch": head_branch,
                        "event": event,
                        "run_status": live_run.get("status"),
                        "sample_job_id": sample_job_id,
                    }
                },
                fetch_missing=bool(sample_job_id is not None and (fetch_inputs or need_inputs)),
                max_fetch=1,
            )
            cached = cache_map.get(run.run_id)
            if cached and isinstance(cached.inputs_json, dict) and cached.inputs_json:
                run_inputs = cached.inputs_json
        except Exception as exc:  # noqa: BLE001
            logger.debug("Skipped inputs cache refresh for run %s: %s", run.run_id, exc)

    matched_rules = match_watch_rules_for_run(
        watch_config,
        workflow_name=run.workflow_name,
        display_name=display_name,
        workflow_path=workflow_path,
        head_branch=head_branch,
        event=event,
        inputs=run_inputs,
    )
    if matched_rules:
        track_failures, track_branch = resolve_tracking_for_matched_rules(
            matched_rules,
            head_branch=head_branch,
            event=event,
            inputs=run_inputs,
            run_name=display_name,
        )
        renamed_branch = track_branch or resolve_branch_alias_for_matched_rules(
            matched_rules,
            head_branch=head_branch,
            event=event,
            inputs=run_inputs,
            run_name=display_name,
        )
    else:
        track_failures, track_branch, renamed_branch = False, None, None
    run, all_jobs, failure_sync = await upsert_run_and_jobs_from_github(
        db,
        run,
        live_run,
        live_jobs,
        repository=f"{owner}/{repo}",
        track_failures=track_failures,
        track_branch=track_branch,
        renamed_branch=renamed_branch,
    )

    await db.commit()
    return run, all_jobs, False, failure_sync


async def refresh_active_runs_from_github(
    db: AsyncSession,
    *,
    limit: int = 20,
    cooldown_seconds: int = 10,
) -> dict[str, Any]:
    """Refresh already-collected non-success runs from GitHub (no new-run discovery; skips succeeded runs)."""
    global _last_active_refresh_ts, _last_active_refresh_result

    now = time.monotonic()
    if now - _last_active_refresh_ts < cooldown_seconds:
        return {**_last_active_refresh_result, "throttled": True}

    async with _active_refresh_lock:
        now = time.monotonic()
        if now - _last_active_refresh_ts < cooldown_seconds:
            return {**_last_active_refresh_result, "throttled": True}

        recent_cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=24)
        in_progress_stmt = (
            select(CIResult)
            .where(
                CIResult.deleted_at.is_(None),
                or_(CIResult.status.is_(None), CIResult.status != "completed"),
            )
            .order_by(CIResult.started_at.desc(), CIResult.id.desc())
            .limit(limit)
        )
        candidates = list((await db.execute(in_progress_stmt)).scalars().all())
        seen_ids = {r.run_id for r in candidates}

        remaining = max(0, limit - len(candidates))
        if remaining > 0:
            recent_non_success_stmt = (
                select(CIResult)
                .where(
                    CIResult.deleted_at.is_(None),
                    CIResult.status == "completed",
                    or_(CIResult.conclusion.is_(None), CIResult.conclusion != "success"),
                    or_(CIResult.completed_at >= recent_cutoff, CIResult.started_at >= recent_cutoff),
                )
                .order_by(CIResult.started_at.desc(), CIResult.id.desc())
                .limit(remaining)
            )
            for row in (await db.execute(recent_non_success_stmt)).scalars().all():
                if row.run_id not in seen_ids:
                    candidates.append(row)
                    seen_ids.add(row.run_id)

        if not candidates:
            result = {
                "checked": 0,
                "updated": 0,
                "skipped": 0,
                "failures_inserted": 0,
                "failures_deleted": 0,
                "throttled": False,
            }
            _last_active_refresh_ts = time.monotonic()
            _last_active_refresh_result = result
            return result

        watch_config = await get_watch_config(db)
        owner, repo = parse_repo_owner_name(watch_config.defaultRepository or "")
        client = _create_interactive_github_client(owner=owner, repo=repo)
        updated = 0
        skipped = 0
        failures_inserted = 0
        failures_deleted = 0
        deadline = time.monotonic() + 12.0
        try:
            for row in candidates:
                if time.monotonic() >= deadline:
                    break
                if is_run_succeeded(row.status, row.conclusion):
                    skipped += 1
                    continue
                try:
                    _, _, was_skipped, f_sync = await refresh_single_run_from_github(
                        db,
                        row.run_id,
                        github_client=client,
                        fetch_inputs=False,
                    )
                    if was_skipped:
                        skipped += 1
                    else:
                        updated += 1
                        failures_inserted += f_sync.get("inserted", 0)
                        failures_deleted += f_sync.get("deleted", 0)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Failed to refresh active run %s: %s", row.run_id, exc)
                    await db.rollback()
        finally:
            await client.close()

        result = {
            "checked": len(candidates),
            "updated": updated,
            "skipped": skipped,
            "failures_inserted": failures_inserted,
            "failures_deleted": failures_deleted,
            "throttled": False,
        }
        _last_active_refresh_ts = time.monotonic()
        _last_active_refresh_result = result
        return result
