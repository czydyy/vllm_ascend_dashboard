"""Collect PR batches, publish results and persist scheduled Daily handoffs."""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from daily_pipeline.case_recommendation.selection import recommended_rows
from daily_pipeline.cases import CaseRecommendationSchedule, case_key
from daily_pipeline.cron import schedule_trigger
from daily_pipeline.trigger_config import TRIGGER_TASK
from infrastructure.clients.daily_pipeline_collection import DailyCollectionClient
from infrastructure.clients.daily_pipeline_config import DAILY_WORKFLOW
from infrastructure.core.github_credentials import daily_github_credential
from infrastructure.db.base import SessionLocal
from infrastructure.persistence.daily_pipeline_cases import (
    CASE_RECOMMENDATION_KEY,
    CASE_RECOMMENDATION_SCHEDULE_KEY,
    DailyCaseRepository,
)
from infrastructure.persistence.daily_pipeline_schedules import enabled_schedule
from infrastructure.persistence.daily_pipeline_settings import read_settings
from infrastructure.persistence.daily_pipeline_tracking import active_daily_failure_times
from infrastructure.persistence.models import DailyCaseRecommendationBatch as Batch
from infrastructure.persistence.models import DailyPipelineTriggerHistory as History
from infrastructure.persistence.models import DailyScheduledDispatch as Dispatch

logger = logging.getLogger(__name__)
WAITING = "waiting"
DISPATCHING = "dispatching"
IN_FLIGHT = (WAITING, DISPATCHING)
ACTIVE_BATCH = ("queued", "running", "failed")
STALE_DISPATCH = timedelta(minutes=5)
PRE_DAILY_SCAN_RETRY_SECONDS = 60


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def scope_settings(db: AsyncSession) -> dict:
    return await read_settings(
        db, "repository", "source_branch", "nightly_config_path", "github_token",
        CASE_RECOMMENDATION_KEY, CASE_RECOMMENDATION_SCHEDULE_KEY,
    )


async def active_dispatch(db: AsyncSession, repository: str, branch: str):
    return await db.scalar(select(Dispatch).where(
        Dispatch.repository == repository, Dispatch.branch == branch,
        Dispatch.status.in_(IN_FLIGHT),
    ).order_by(Dispatch.scheduled_at).limit(1))


async def latest_batch(db: AsyncSession, repository: str, branch: str, window_start: datetime | None = None):
    query = select(Batch).where(
        Batch.repository == repository, Batch.branch == branch, Batch.status != "superseded",
    )
    if window_start is not None:
        query = query.where(Batch.window_start == window_start)
    return await db.scalar(query.order_by(Batch.id.desc()).limit(1))


async def window_start_for(db: AsyncSession, repository: str, branch: str, now: datetime) -> datetime:
    covered = await db.scalar(select(Batch.scanned_at).join(Dispatch, Dispatch.batch_id == Batch.id).where(
        Dispatch.repository == repository, Dispatch.branch == branch, Dispatch.status == "completed",
    ).order_by(Dispatch.scheduled_at.desc()).limit(1))
    if covered is not None:
        return covered
    previous = await db.scalar(select(History.triggered_at).where(
        History.repository == repository, History.source_branch == branch, History.workflow == DAILY_WORKFLOW,
        History.run_id.is_not(None),
    ).order_by(History.triggered_at.desc()).limit(1))
    if previous is not None:
        return previous
    latest = await latest_batch(db, repository, branch)
    return latest.window_start if latest else now


def next_check(policy, cron, latest, now: datetime) -> tuple[bool, datetime | None]:
    if policy.strategy == "interval":
        return latest is None or (now - latest.checked_at).total_seconds() >= policy.intervalMinutes * 60, None
    if cron is None:
        return False, None
    next_run = schedule_trigger(*cron).get_next_fire_time(None, now.replace(tzinfo=UTC))
    if next_run is None:
        return False, None
    scheduled_at = next_run.astimezone(UTC).replace(tzinfo=None)
    check_due = (scheduled_at - now).total_seconds() <= policy.leadMinutes * 60
    return check_due and (latest is None or latest.planned_for != scheduled_at), scheduled_at


@dataclass
class ScanRetry:
    scope: tuple | None = None
    attempted_at: datetime | None = None


async def scan_recommendations(retry: ScanRetry | None = None) -> None:
    checked = utcnow()
    async with SessionLocal() as db:
        settings = await scope_settings(db)
        repository, branch = settings.get("repository"), settings.get("source_branch")
        path = settings.get("nightly_config_path")
        if settings.get(CASE_RECOMMENDATION_KEY) != "true" or not (repository and branch and path):
            return
        if await active_dispatch(db, repository, branch):
            return
        start = await window_start_for(db, repository, branch, checked)
        latest = await latest_batch(db, repository, branch, start)
        policy = CaseRecommendationSchedule.model_validate_json(settings.get(CASE_RECOMMENDATION_SCHEDULE_KEY) or "{}")
        schedule = await enabled_schedule(db, TRIGGER_TASK)
        due, planned_for = next_check(policy, schedule, latest, checked)
        if not due:
            return
    retry_scope = (repository, branch, path, policy.model_dump_json(), schedule, planned_for)
    retry_seconds = policy.intervalMinutes * 60 if policy.strategy == "interval" else PRE_DAILY_SCAN_RETRY_SECONDS
    if retry and retry.scope == retry_scope and retry.attempted_at and (
        checked - retry.attempted_at
    ).total_seconds() < retry_seconds:
        return
    try:
        token = daily_github_credential(settings)
        if token is None:
            raise ValueError("用例推荐需要 Daily GitHub Token")
        async with DailyCollectionClient(repository, token, audit_source="daily_case_recommendation") as client:
            head = await client.json(f"{client.prefix}/commits/{quote(branch, safe='')}")
            cutoff = utcnow()
            merged = await client.merged_pull_requests(branch, start, cutoff, include_metadata=False)
    except Exception as exc:
        if retry is not None:
            retry.scope, retry.attempted_at = retry_scope, checked
        logger.warning("Daily recommendation scan failed scope=%s@%s error_type=%s", repository, branch, type(exc).__name__)
        return
    if retry is not None:
        retry.scope, retry.attempted_at = None, None
    pulls = [
        {"number": pull["pr_number"], "title": pull["title"][:250], "sha": pull["merge_sha"]}
        for pull in sorted(merged, key=lambda item: (item["merged_at"], item["pr_number"]))
    ]

    async with SessionLocal.begin() as db:
        await DailyCaseRepository(db).lock_recommendation_state()
        current = await scope_settings(db)
        # A changed schedule, scope or locked dispatch invalidates a scan in flight.
        same_config = all(current.get(key) == settings.get(key) for key in (
            "repository", "source_branch", "nightly_config_path",
            CASE_RECOMMENDATION_KEY, CASE_RECOMMENDATION_SCHEDULE_KEY,
        ))
        if not same_config or await active_dispatch(db, repository, branch):
            return
        if await enabled_schedule(db, TRIGGER_TASK) != schedule:
            return
        if await window_start_for(db, repository, branch, checked) != start:
            return
        latest = await latest_batch(db, repository, branch, start)
        current_prs = [(pull["number"], pull["sha"]) for pull in pulls]
        if latest is not None and latest.catalog_path == path and current_prs == [
            (pull["number"], pull["sha"]) for pull in latest.pulls
        ]:
            latest.checked_at = cutoff
            latest.planned_for = planned_for
            if latest.status == "completed":
                latest.scanned_at = cutoff
            return
        if latest is not None and latest.status in ACTIVE_BATCH:
            latest.status = "superseded"
            latest.claim = None
            latest.lease_until = None
        batch = Batch(
            repository=repository, branch=branch, catalog_path=path, source_sha=head["sha"],
            window_start=start, scanned_at=cutoff, checked_at=cutoff, planned_for=planned_for,
            pulls=pulls, status="queued" if pulls else "completed", candidates=None if pulls else [],
        )
        db.add(batch)
        if not pulls:
            await publish_recommendations(db, branch, [])
        logger.info("Daily recommendation batch queued PRs=%d scope=%s@%s", len(pulls), repository, branch)


async def publish_recommendations(db: AsyncSession, branch: str, candidates: list[dict]) -> None:
    repo = DailyCaseRepository(db)
    rows = await repo.list_cases(for_update=True)
    limits = await repo.selection_limits()
    failures = await active_daily_failure_times(db)
    scoped = [row for row in rows if row.is_daily or row.source_branch == branch]
    picked = {case_key(row) for row in recommended_rows(
        scoped, (candidate["caseId"] for candidate in candidates), limits, failures
    )}
    for row in rows:
        row.is_agent_recommended = row.source_branch == branch and case_key(row) in picked


async def queue_scheduled_dispatch(cron: str, scheduled_at: datetime) -> bool:
    """Return True when the configured recommendation flow owns this dispatch."""
    async with SessionLocal.begin() as db:
        await DailyCaseRepository(db).lock_recommendation_state()
        config = await scope_settings(db)
        repository, branch = config.get("repository"), config.get("source_branch")
        if config.get(CASE_RECOMMENDATION_KEY) != "true" or not (repository and branch):
            return False
        if await active_dispatch(db, repository, branch):
            logger.info("Daily already has a pending scheduled dispatch scope=%s@%s", repository, branch)
            return True
        existing = await db.scalar(select(Dispatch.id).where(
            Dispatch.repository == repository, Dispatch.branch == branch, Dispatch.scheduled_at == scheduled_at,
        ))
        if existing:
            return True
        start = await window_start_for(db, repository, branch, scheduled_at)
        batch = await latest_batch(db, repository, branch, start)
        db.add(Dispatch(
            repository=repository, branch=branch, cron=cron, scheduled_at=scheduled_at, status=WAITING,
            batch_id=batch.id if batch else None,
        ))
        if batch and batch.status != "completed":
            logger.info("Scheduled Daily waiting for recommendation batch_id=%s scheduled_at=%s", batch.id, scheduled_at)
        return True


async def claim_scheduled_dispatch():
    now = utcnow()
    async with SessionLocal.begin() as db:
        await DailyCaseRepository(db).lock_recommendation_state()
        stale = (await db.scalars(select(Dispatch).where(
            Dispatch.status == DISPATCHING, Dispatch.claimed_at < now - STALE_DISPATCH,
        ))).all()
        for row in stale:
            row.status = "uncertain"
            row.error = "触发结果未确认，请查看 GitHub Actions 记录"

        settings = await scope_settings(db)
        current = (settings.get("repository"), settings.get("source_branch"))
        waiting = (await db.scalars(select(Dispatch).where(Dispatch.status == WAITING))).all()
        for dispatch in waiting:
            if (dispatch.repository, dispatch.branch) != current:
                dispatch.status = "failed"
                dispatch.error = "Daily 仓库或分支已变更"
        await db.flush()
        row = (await db.execute(select(Dispatch, Batch).outerjoin(Batch, Batch.id == Dispatch.batch_id).where(
            Dispatch.status == WAITING, or_(Dispatch.batch_id.is_(None), Batch.status == "completed"),
        ).order_by(Dispatch.scheduled_at).limit(1))).one_or_none()
        if row is None:
            return None
        dispatch, batch = row
        dispatch.status = DISPATCHING
        dispatch.claimed_at = now
        ranked_ids = [candidate["caseId"] for candidate in batch.candidates or []] if batch else []
        return dispatch, ranked_ids


async def recommendation_preview(db: AsyncSession) -> dict:
    settings = await scope_settings(db)
    repository, branch = settings.get("repository"), settings.get("source_branch")
    cases = await DailyCaseRepository(db).recommended_cases()
    if settings.get(CASE_RECOMMENDATION_KEY) != "true" or not (repository and branch):
        return {"status": "disabled", "cases": cases}
    dispatch = await active_dispatch(db, repository, branch)
    if dispatch and dispatch.batch_id is not None:
        current = await db.get(Batch, dispatch.batch_id)
    else:
        start = await window_start_for(db, repository, branch, utcnow())
        current = await latest_batch(db, repository, branch, start)
    completed = await db.scalar(select(Batch).where(
        Batch.repository == repository, Batch.branch == branch, Batch.status == "completed",
    ).order_by(Batch.id.desc()).limit(1))
    reasons = {item["caseId"]: item for item in (completed.candidates or [])} if completed else {}
    for case in cases:
        candidate = reasons.get(f'{case["hardware"].lower()}:{case["name"]}')
        if candidate:
            case.update(reason=candidate["reason"], prNumbers=candidate["prNumbers"])
    return {
        "status": current.status if current else "idle",
        "cases": cases,
        "scannedAt": completed.scanned_at.replace(tzinfo=UTC).isoformat() if completed else None,
        "scheduledAt": dispatch.scheduled_at.replace(tzinfo=UTC).isoformat() if dispatch else None,
        "error": current.error if current and current.status == "failed" else None,
    }


async def dispatch_uncertain(dispatch_id: int) -> None:
    async with SessionLocal.begin() as db:
        row = await db.get(Dispatch, dispatch_id, with_for_update=True)
        if row is not None and row.status == DISPATCHING:
            row.status = "uncertain"
            row.error = "触发结果未确认，请查看 GitHub Actions 记录"
