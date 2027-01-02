"""Collect and materialize Nightly test data.

The Scheduler only creates a durable task.  Repository access and all writes
to ``nightly_test_cases``/``daily_failure_records`` belong to the Collector so
that the same workflow is valid in local, Linux, and horizontally scaled
deployments.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import UTC, date, datetime, timedelta, timezone

from sqlalchemy import delete, func, or_, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from collector.ci import CICollector
from infrastructure.clients.github_cache import get_github_cache_for_repo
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
from services.ci_nightly_config import (
    hardware_from_workflow_name,
    prune_unmatched_nightly_branches,
    resolve_nightly_sync_branches,
    sync_nightly_cases_from_yaml_content,
)
from services.ci_run_sync import (
    ACTIONABLE_FAILURE_CONCLUSIONS,
    CANCELLED_JOB_CATEGORY,
    CANCELLED_JOB_NOTE,
    FAILED_JOB_CONCLUSIONS,
    RERUN_SUCCESS_NOTE,
    apply_cancelled_failure_defaults,
    mark_rerun_succeeded_note,
    parse_repo_owner_name,
    resolve_run_archive_timestamp,
    resolve_tracked_branch_map_for_watch_config,
)
from services.ci_workflow_watch import get_watch_config
from tooling.model_fo_mapping import (
    load_model_fo_and_pl_mappings,
    lookup_case_model_fo,
    lookup_case_pl,
)
from tooling.parsers.nightly_config_parser import CONFIG_PATH

logger = logging.getLogger(__name__)

BEIJING_TZ = timezone(timedelta(hours=8))
_SYNC_LOCK_NAME = "vllm_dashboard:nightly_data_sync"
_MATERIALIZATION_LOCK_RETRIES = 3
_MATERIALIZATION_LOCK_RETRY_SECONDS = 0.25


class NightlyDataCollector:
    """Snapshot Nightly YAML and materialize failed Nightly jobs."""

    def __init__(self, db: AsyncSession):
        self.db = db
        # Job IDs materialized during the most recent sync. The Collector
        # uses this narrow set to enqueue automatic failure analysis without
        # replaying the entire historical failure table on every CI sync.
        self.last_materialized_job_ids: set[int] = set()

    def _get_cache(self, owner: str | None = None, repo: str | None = None):
        """Return the bare mirror facade, bootstrapping a clean deployment."""
        cache = get_github_cache_for_repo(
            owner or settings.GITHUB_OWNER,
            repo or settings.GITHUB_REPO,
        )
        if not cache._is_repo_cloned() and not cache.clone():
            raise RuntimeError(
                "vllm-ascend repository cache is unavailable; "
                f"expected {cache.cache_dir}"
            )
        return cache

    async def sync(self) -> dict[str, int]:
        """Run both stages once globally, even when CI and scheduler overlap."""

        # GET_LOCK is connection-scoped. Hold it on a dedicated connection so
        # commits performed by the working session cannot accidentally release
        # it before daily_failure_records materialization has finished.
        engine = self.db.bind
        if engine is None:
            raise RuntimeError("Nightly data synchronization requires a bound database engine")
        async with engine.connect() as lock_connection:
            acquired = (await lock_connection.execute(
                text("SELECT GET_LOCK(:lock_name, 0)"),
                {"lock_name": _SYNC_LOCK_NAME},
            )).scalar_one()
            if acquired != 1:
                logger.info("Nightly data synchronization skipped: another worker holds the lock")
                return {"nightly_test_cases": 0, "daily_failure_records": 0}
            try:
                for attempt in range(_MATERIALIZATION_LOCK_RETRIES):
                    try:
                        snapshot_count = await self.snapshot_configs()
                        failure_count = await self.populate_daily_failure_records()
                        return {
                            "nightly_test_cases": snapshot_count,
                            "daily_failure_records": failure_count,
                        }
                    except OperationalError as exc:
                        if not self._is_transient_lock_error(exc):
                            raise
                        await self.db.rollback()
                        if attempt + 1 >= _MATERIALIZATION_LOCK_RETRIES:
                            logger.error(
                                "Nightly data materialization exhausted %d lock retries",
                                _MATERIALIZATION_LOCK_RETRIES,
                            )
                            raise
                        delay = _MATERIALIZATION_LOCK_RETRY_SECONDS * (attempt + 1)
                        logger.warning(
                            "Nightly data materialization hit a transient database lock; "
                            "retrying in %.2fs (%d/%d)",
                            delay,
                            attempt + 1,
                            _MATERIALIZATION_LOCK_RETRIES,
                        )
                        await asyncio.sleep(delay)
            finally:
                await lock_connection.execute(
                    text("SELECT RELEASE_LOCK(:lock_name)"),
                    {"lock_name": _SYNC_LOCK_NAME},
                )

    @staticmethod
    def _is_transient_lock_error(exc: OperationalError) -> bool:
        """Return whether MySQL can safely retry this transaction-level conflict."""
        original = getattr(exc, "orig", None)
        errno = getattr(original, "errno", None)
        if errno is None and getattr(original, "args", None):
            errno = original.args[0]
        return errno in (1205, 1213)

    async def snapshot_configs(self) -> int:
        """Sync latest ``nightly_config.yaml`` cases for configured branches into ``nightly_test_cases``."""

        watch_cfg = await get_watch_config(self.db)
        repository = (watch_cfg.defaultRepository or "").strip()
        patterns_str = (watch_cfg.nightlySyncBranchPatterns or "").strip()
        if not repository or not patterns_str or not watch_cfg.nightlySyncIntervalMinutes:
            logger.info("Skipping Nightly config sync: repository, interval, or branch regex not configured")
            return 0

        owner, repo = parse_repo_owner_name(repository)
        cache = self._get_cache(owner, repo)

        target_branches = await resolve_nightly_sync_branches(
            self.db,
            repository,
            patterns_str,
            fetch_github=False,
        )

        total = 0
        for branch in target_branches:
            content = cache.get_file_content(CONFIG_PATH, branch)
            if content is None:
                logger.warning("Unable to read Nightly config at ref %s", branch)
                continue
            stats = await sync_nightly_cases_from_yaml_content(
                self.db,
                branch=branch,
                raw_yaml=content,
            )
            total += stats["total"]

        pruned = await prune_unmatched_nightly_branches(self.db, patterns_str)
        fo_map, pl_map = await load_model_fo_and_pl_mappings(self.db)
        backfill_count = await self._backfill_missing_snapshot_model_fo(fo_map, pl_map)

        if total or backfill_count or pruned:
            await self.db.commit()
        logger.info(
            "Nightly config sync completed: %d entries across %d matched branches "
            "(patterns=%r, %d pruned, %d FOs backfilled)",
            total,
            len(target_branches),
            patterns_str,
            pruned,
            backfill_count,
        )
        return total

    async def _backfill_missing_snapshot_model_fo(
        self,
        fo_map: dict[str, str],
        pl_map: dict[str, str] | None = None,
    ) -> int:
        """Fill empty ``nightly_test_cases.model_fo`` / ``pl`` values from ``model_fo_mappings`` by case name."""

        if not fo_map and not pl_map:
            return 0

        conditions = []
        if fo_map:
            conditions.extend(
                [
                    NightlyTestCase.model_fo.is_(None),
                    func.trim(NightlyTestCase.model_fo) == "",
                ]
            )
        if pl_map:
            conditions.extend(
                [
                    NightlyTestCase.pl.is_(None),
                    func.trim(NightlyTestCase.pl) == "",
                ]
            )
        result = await self.db.execute(select(NightlyTestCase).where(or_(*conditions)))
        from tooling.model_fo_mapping import lookup_model_fo

        backfilled = 0
        for case_row in result.scalars().all():
            updated_row = False
            if fo_map and not (getattr(case_row, "model_fo", None) or "").strip():
                model_fo = (
                    lookup_case_model_fo(fo_map, getattr(case_row, "job_name", None))
                    or lookup_model_fo(fo_map, getattr(case_row, "test_model", None))
                )
                if model_fo:
                    case_row.model_fo = model_fo
                    updated_row = True
            if pl_map and not (getattr(case_row, "pl", None) or "").strip():
                pl_val = lookup_case_pl(pl_map, getattr(case_row, "job_name", None))
                if pl_val:
                    case_row.pl = pl_val
                    updated_row = True
            if updated_row:
                backfilled += 1
        return backfilled

    async def populate_daily_failure_records(self) -> int:
        """Materialize failed or cancelled Nightly jobs matched to YAML snapshots.

        Cancellation is not a test failure and is excluded from test-board
        execution results, but it is still an operational state that must be
        retained in DailyFailureTracking for follow-up.
        """

        self.last_materialized_job_ids.clear()

        cutoff = datetime.now(UTC) - timedelta(days=14)

        result = await self.db.execute(
            select(CIJob).where(
                or_(
                    CIJob.started_at >= cutoff,
                    CIJob.completed_at >= cutoff,
                ),
                CIJob.conclusion.in_(
                    ["failure", "timed_out", "startup_failure", "cancelled"]
                ),
            )
        )
        tracked_jobs = result.scalars().all()

        # A Nightly workflow is one reporting batch.  Prefer its final
        # workflow timestamp so every job in a run crossing midnight lands
        # on the same reporting day. Only jobs belonging to a persisted
        # Workflow run can enter the daily failure tracker.
        workflow_completed_at: dict[int, datetime | None] = {}
        workflow_names: dict[int, str] = {}
        workflow_attempt: dict[int, int | None] = {}
        workflow_branch: dict[int, str | None] = {}
        workflow_event: dict[int, str | None] = {}
        workflow_run_entries: dict[int, dict[str, object]] = {}
        run_ids = {job.run_id for job in tracked_jobs if job.run_id is not None}
        if run_ids:
            workflow_result = await self.db.execute(
                select(
                    CIResult.run_id,
                    CIResult.workflow_name,
                    CIResult.completed_at,
                    CIResult.started_at,
                    CIResult.branch,
                    CIResult.data,
                    CIResult.event,
                ).where(
                    CIResult.run_id.in_(run_ids),
                    CIResult.deleted_at.is_(None),
                )
            )
            for run_id, workflow_name, completed_at, started_at, branch, run_data, event in workflow_result.all():
                workflow_names[run_id] = workflow_name
                workflow_completed_at[run_id] = resolve_run_archive_timestamp(
                    run_data, completed_at, started_at
                )
                workflow_branch[run_id] = branch
                workflow_attempt[run_id] = extract_run_attempt(run_data)
                workflow_event[run_id] = event
                payload: dict[str, object] = {}
                if isinstance(run_data, dict):
                    payload = run_data
                elif isinstance(run_data, str) and run_data.strip():
                    try:
                        parsed = json.loads(run_data)
                        if isinstance(parsed, dict):
                            payload = parsed
                    except Exception:  # noqa: BLE001
                        payload = {}
                workflow_run_entries[run_id] = {
                    "run_id": run_id,
                    "workflow_name": workflow_name,
                    "display_name": str(payload.get("name") or payload.get("display_title") or workflow_name or ""),
                    "workflow_path": payload.get("path"),
                    "branch": branch,
                    "event": event,
                }

        tracked_jobs = [
            job for job in tracked_jobs
            if workflow_names.get(job.run_id) == job.workflow_name
        ]

        # Attempt-1 baseline rule for multi-attempt runs:
        # Attempt 1 (earliest executed attempt) is the baseline; subsequent
        # attempts can overwrite failures with ``success`` or upgrade an
        # earlier ``cancelled`` attempt to an actionable failure. Load all jobs
        # (including successes) for multi-attempt runs (or runs lacking
        # ``run_attempt`` metadata that already contain duplicate job names) so
        # single-attempt runs incur zero extra queries.
        job_key_counts_by_run: dict[int, dict[tuple[str, str], int]] = {}
        for job in tracked_jobs:
            if job.run_id is None:
                continue
            counts = job_key_counts_by_run.setdefault(job.run_id, {})
            jk = (job.workflow_name or "", job.job_name or "")
            counts[jk] = counts.get(jk, 0) + 1
        duplicate_job_run_ids = {
            rid
            for rid, counts in job_key_counts_by_run.items()
            if any(cnt > 1 for cnt in counts.values())
        }
        multi_attempt_run_ids = sorted(
            {
                job.run_id
                for job in tracked_jobs
                if job.run_id is not None
                and (
                    (workflow_attempt.get(job.run_id) or 1) > 1
                    or (workflow_attempt.get(job.run_id) is None and job.run_id in duplicate_job_run_ids)
                )
            }
        )
        succeeded_by_run: dict[int, set[str]] = {}
        if multi_attempt_run_ids:
            multi_rows = (
                await self.db.execute(
                    select(CIJob).where(CIJob.run_id.in_(multi_attempt_run_ids))
                )
            ).scalars().all()
            jobs_by_multi_run: dict[int, list[CIJob]] = {}
            for row in multi_rows:
                if workflow_names.get(row.run_id) == row.workflow_name:
                    jobs_by_multi_run.setdefault(row.run_id, []).append(row)
            single_attempt_jobs = [
                job for job in tracked_jobs if job.run_id not in jobs_by_multi_run
            ]
            resolved_multi_jobs: list[CIJob] = []
            for rid, run_jobs in jobs_by_multi_run.items():
                for eff in resolve_effective_run_jobs(run_jobs):
                    eff_concl = (eff.conclusion or "").strip().lower()
                    if eff_concl == "success":
                        succeeded_by_run.setdefault(rid, set()).add(eff.job_name)
                    elif eff_concl in FAILED_JOB_CONCLUSIONS:
                        resolved_multi_jobs.append(eff)
            tracked_jobs = single_attempt_jobs + resolved_multi_jobs

        # Collapse any remaining duplicate (run_id, workflow_name, job_name) rows
        # deterministically via resolve_effective_run_jobs without extra queries.
        remaining_dup_runs = duplicate_job_run_ids - set(multi_attempt_run_ids)
        if remaining_dup_runs:
            non_dup_jobs = [job for job in tracked_jobs if job.run_id not in remaining_dup_runs]
            by_dup_run: dict[int, list[CIJob]] = {}
            for job in tracked_jobs:
                if job.run_id in remaining_dup_runs:
                    by_dup_run.setdefault(job.run_id, []).append(job)
            collapsed_dup_jobs: list[CIJob] = []
            for run_jobs in by_dup_run.values():
                collapsed_dup_jobs.extend(resolve_effective_run_jobs(run_jobs))
            tracked_jobs = non_dup_jobs + collapsed_dup_jobs

        # Enforce Workflow Watch Rules as the single source of truth:
        # when watch rules are configured, ONLY runs matching at least one
        # enabled rule with `trackFailures=True` may enter DailyFailureRecord.
        # Only fall back to the legacy `/nightly pr` heuristic when no watch
        # rules exist at all.
        watch_cfg = await get_watch_config(self.db)
        has_watch_rules_config = bool(watch_cfg.rules)
        tracked_branch_by_run_id: dict[int, str | None] = {}
        purged_count = 0
        if has_watch_rules_config:
            candidate_run_ids = {job.run_id for job in tracked_jobs if job.run_id is not None}
            candidate_entries = [
                workflow_run_entries[rid]
                for rid in candidate_run_ids
                if rid in workflow_run_entries
            ]
            tracked_branch_by_run_id = await resolve_tracked_branch_map_for_watch_config(
                self.db,
                watch_cfg,
                candidate_entries,
            )
            tracked_jobs = [
                job for job in tracked_jobs if job.run_id in tracked_branch_by_run_id
            ]
        else:
            excluded_run_ids = {
                job.run_id
                for job in tracked_jobs
                if self._is_pr_nightly_job(job, workflow_event.get(job.run_id))
            }
            if excluded_run_ids:
                purge_result = await self.db.execute(
                    delete(DailyFailureRecord).where(
                        DailyFailureRecord.run_id.in_(excluded_run_ids)
                    )
                )
                purged_count = int(getattr(purge_result, "rowcount", 0) or 0)
                tracked_jobs = [
                    job for job in tracked_jobs if job.run_id not in excluded_run_ids
                ]

        snapshot_result = await self.db.execute(select(NightlyTestCase))
        snapshots = snapshot_result.scalars().all()
        cases_by_branch_hw: dict[tuple[str, str], list[NightlyTestCase]] = {}
        for case_row in snapshots:
            cases_by_branch_hw.setdefault(
                (case_row.source_branch, case_row.hardware),
                [],
            ).append(case_row)

        existing_result = await self.db.execute(select(DailyFailureRecord))
        existing_records = existing_result.scalars().all()
        existing_by_job_id = {
            record.job_id: record
            for record in existing_records
            if record.job_id is not None
        }
        existing_by_run_job = {
            (record.run_id, record.workflow_name, record.job_name): record
            for record in existing_records
        }
        locked_run_date_by_run: dict[int, str] = {}
        for record in existing_records:
            if record.run_id is not None and record.report_date is not None:
                rd_str = str(record.report_date)
                prev_rd = locked_run_date_by_run.get(record.run_id)
                if prev_rd is None or rd_str < prev_rd:
                    locked_run_date_by_run[record.run_id] = rd_str

        new_count = 0
        corrected_count = 0
        if succeeded_by_run:
            for rec in existing_records:
                if getattr(rec, "deleted_at", None) is not None:
                    continue
                if rec.run_id in succeeded_by_run and rec.job_name in succeeded_by_run[rec.run_id]:
                    next_notes = mark_rerun_succeeded_note(rec.notes)
                    if next_notes != rec.notes:
                        rec.notes = next_notes
                        corrected_count += 1
        for job in tracked_jobs:
            is_rerun = (workflow_attempt.get(job.run_id) or 1) > 1
            locked_run_date = locked_run_date_by_run.get(job.run_id) if is_rerun else None
            report_date = locked_run_date or self._report_date_for_job(
                job,
                workflow_completed_at.get(job.run_id),
            )
            if report_date is None:
                continue
            actual_branch = self._source_branch_for_job(
                job,
                workflow_branch.get(job.run_id),
            )
            branch = (tracked_branch_by_run_id.get(job.run_id) or "").strip() or actual_branch
            key = (job.run_id, job.workflow_name, job.job_name)

            snapshot = self._match_snapshot(
                cases_by_branch_hw,
                source_branch=actual_branch,
                workflow_name=job.workflow_name,
                job_name=job.job_name or "",
            )
            if snapshot is None:
                # This intentionally filters infrastructure jobs such as
                # ``Build image`` and ``Remove node taints``.
                continue

            # Key daily failure records by (run_id, workflow_name, job_name) so
            # multiple runs of the same workflow on the same calendar day are
            # tracked independently without colliding.
            existing = existing_by_run_job.get(key)
            if existing is None and job.job_id is not None:
                existing = existing_by_job_id.get(job.job_id)

            github_url = (
                f"https://github.com/{settings.GITHUB_OWNER}/{settings.GITHUB_REPO}"
                f"/actions/runs/{job.run_id}/job/{job.job_id}"
                if job.job_id
                else None
            )

            if existing is not None:
                # Never resurrect or mutate a soft-deleted failure record during sync.
                if getattr(existing, "deleted_at", None) is not None:
                    continue
                # Within the same run, an earlier cancelled attempt may upgrade
                # to an actionable failure on rerun, while an actionable failure
                # baseline is never overwritten by later non-success attempts.
                prev_conclusion = getattr(existing, "conclusion", None)
                prev_conclusion_norm = (prev_conclusion or "").strip().lower()
                incoming_conclusion_norm = (job.conclusion or "").strip().lower()
                previous_job_id = existing.job_id
                same_run = existing.run_id == job.run_id
                is_different_job = (
                    previous_job_id is not None
                    and job.job_id is not None
                    and int(previous_job_id) != int(job.job_id)
                )
                is_cancelled_to_actionable_upgrade = (
                    prev_conclusion_norm == "cancelled"
                    and incoming_conclusion_norm in ACTIONABLE_FAILURE_CONCLUSIONS
                )
                upgraded_to_failure = False
                row_corrected = False
                if not (same_run and is_different_job) or is_cancelled_to_actionable_upgrade:
                    if (
                        incoming_conclusion_norm in ACTIONABLE_FAILURE_CONCLUSIONS
                        and prev_conclusion_norm not in ACTIONABLE_FAILURE_CONCLUSIONS
                    ):
                        existing.run_id = job.run_id
                        existing.job_id = job.job_id
                        existing.conclusion = job.conclusion
                        existing.started_at = job.started_at
                        existing.completed_at = job.completed_at
                        existing.duration_seconds = job.duration_seconds
                        existing.hardware = job.hardware
                        existing.github_job_url = github_url
                        row_corrected = True
                        if previous_job_id is not None:
                            existing_by_job_id.pop(previous_job_id, None)
                        if job.job_id is not None:
                            existing_by_job_id[job.job_id] = existing
                        apply_cancelled_failure_defaults(
                            existing,
                            conclusion=job.conclusion,
                            prev_conclusion=prev_conclusion,
                        )
                        if (
                            job.job_id is not None
                            and (previous_job_id != job.job_id or prev_conclusion_norm == "cancelled")
                            and RERUN_SUCCESS_NOTE not in (getattr(existing, "notes", None) or "")
                        ):
                            upgraded_to_failure = True
                    elif (
                        incoming_conclusion_norm == "cancelled"
                        and prev_conclusion_norm not in ACTIONABLE_FAILURE_CONCLUSIONS
                    ):
                        if apply_cancelled_failure_defaults(
                            existing,
                            conclusion=job.conclusion,
                            prev_conclusion=prev_conclusion,
                        ):
                            row_corrected = True
                target_report_date = (
                    report_date
                    if (not is_rerun and str(existing.report_date) != report_date)
                    else str(existing.report_date)
                )
                if target_report_date != str(existing.report_date) or existing.source_branch != branch:
                    existing.report_date = date.fromisoformat(target_report_date)
                    existing.source_branch = branch
                    row_corrected = True
                if row_corrected:
                    corrected_count += 1
                # Only newly created rows or existing rows newly upgraded from
                # a non-failure conclusion (e.g. cancelled -> rerun failure)
                # should trigger automatic analysis. Re-adding untouched
                # historical rows would replay up to 14 days of old failures on
                # every sync.
                if upgraded_to_failure and job.job_id is not None and existing.job_id == job.job_id:
                    self.last_materialized_job_ids.add(job.job_id)
                continue

            is_cancelled = (job.conclusion or "").strip().lower() == "cancelled"
            record = DailyFailureRecord(
                report_date=date.fromisoformat(report_date),
                source_branch=branch,
                workflow_name=job.workflow_name,
                job_name=job.job_name,
                run_id=job.run_id,
                job_id=job.job_id,
                conclusion=job.conclusion,
                started_at=job.started_at,
                completed_at=job.completed_at,
                duration_seconds=job.duration_seconds,
                hardware=job.hardware,
                display_name=snapshot.display_name,
                test_model=snapshot.test_model,
                model_fo=snapshot.model_fo,
                owner_group_pl=getattr(snapshot, "pl", None),
                owner=snapshot.owner,
                deployment_type=snapshot.deployment_type,
                processing_status="未处理",
                is_ci_issue=True if is_cancelled else None,
                problem_category=CANCELLED_JOB_CATEGORY if is_cancelled else None,
                notes=CANCELLED_JOB_NOTE if is_cancelled else None,
                github_job_url=github_url,
            )
            self.db.add(record)
            # Keep the in-memory indexes in sync with pending inserts so
            # duplicate job payloads for the same (run_id, workflow_name, job_name)
            # within a single batch never trip the unique constraint.
            if job.job_id is not None:
                existing_by_job_id[job.job_id] = record
                if not is_cancelled:
                    self.last_materialized_job_ids.add(job.job_id)
            existing_by_run_job[key] = record
            if job.run_id is not None:
                prev_rd = locked_run_date_by_run.get(job.run_id)
                if prev_rd is None or report_date < prev_rd:
                    locked_run_date_by_run[job.run_id] = report_date
            new_count += 1

        if new_count or corrected_count or purged_count:
            await self.db.commit()
        logger.info(
            "Daily failure materialization completed: %d new, %d corrected, "
            "%d stale /nightly rows removed from %d tracked jobs",
            new_count,
            corrected_count,
            purged_count,
            len(tracked_jobs),
        )
        return new_count

    @staticmethod
    def _is_pr_nightly_job(job: CIJob, workflow_event: str | None) -> bool:
        """Identify a persisted test job that executed PR-only Nightly steps."""
        steps = getattr(job, "steps_data", None)
        if isinstance(steps, str):
            try:
                steps = json.loads(steps)
            except (TypeError, ValueError):
                steps = []
        if not isinstance(steps, list):
            steps = []
        return CICollector._is_pr_nightly_dispatch(
            {"event": workflow_event},
            [
                {
                    "name": job.job_name,
                    "conclusion": job.conclusion,
                    "steps": steps,
                }
            ],
        )

    @staticmethod
    def _report_date_for_job(
        job: CIJob,
        workflow_completed_at: datetime | None = None,
    ) -> str | None:
        """Return the Nightly reporting day in Beijing time.

        A Nightly workflow triggered before midnight can finish and produce
        its result after midnight.  The whole workflow batch belongs to the
        latter day, so workflow completion time is authoritative.  Job
        completion and then job start time are fallbacks for incomplete API
        data.
        Naive database timestamps are treated as UTC, matching the project's
        storage convention.
        """

        event_time = workflow_completed_at or job.completed_at or job.started_at
        if event_time is None:
            return None
        if event_time.tzinfo is None:
            event_time = event_time.replace(tzinfo=UTC)
        return event_time.astimezone(BEIJING_TZ).date().isoformat()

    @staticmethod
    def _source_branch_for_job(
        job: CIJob,
        workflow_branch: str | None = None,
    ) -> str:
        """Return the authoritative Git branch for a collected Nightly job.

        GitHub's workflow ``head_branch`` is persisted as ``CIResult.branch``
        and in the raw job payload. Job names are display text and may replace
        ``/`` with ``-`` (for example ``releases/v0.26.0rc`` becomes
        ``releases-v0.26.0rc``), so parsing the name is only a legacy fallback.
        """

        if workflow_branch and workflow_branch.strip():
            return workflow_branch.strip()

        payload = job.data
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except (TypeError, ValueError):
                payload = None
        if isinstance(payload, dict):
            head_branch = payload.get("head_branch")
            if isinstance(head_branch, str) and head_branch.strip():
                return head_branch.strip()

        branch_match = re.match(r"^\S+\s+\(([^,]+),", job.job_name or "")
        fallback = branch_match.group(1).strip() if branch_match else "main"
        hyphen_match = re.match(
            r"^releases-(v\d+(?:\.\d+)+(?:[-._A-Za-z0-9]*)?)$",
            fallback,
            re.IGNORECASE,
        )
        return f"releases/{hyphen_match.group(1)}" if hyphen_match else fallback

    @staticmethod
    def _match_snapshot(
        cases_by_branch_hw: dict[tuple[str, str], list[NightlyTestCase]],
        *,
        source_branch: str,
        workflow_name: str,
        job_name: str,
    ) -> NightlyTestCase | None:
        """Match a failed job to the latest Nightly case definition for its branch and hardware."""
        hardware = hardware_from_workflow_name(workflow_name)
        for candidate in cases_by_branch_hw.get((source_branch, hardware), []):
            if candidate.job_name in job_name or (
                candidate.section != "accuracy"
                and candidate.test_model
                and candidate.test_model in job_name
            ):
                return candidate
        return None
