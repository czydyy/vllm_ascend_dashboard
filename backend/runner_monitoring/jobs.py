"""Queue and active-job feed for runner monitoring."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from contracts.schemas.runner_monitoring import RunnerJob
from infrastructure.persistence.models import CIJob, CINpuJobFact
from runner_monitoring.catalog import match_job_targets

_ACTIVE_STATUSES = ("queued", "in_progress", "waiting", "pending")


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat()


def _waiting_seconds(queued_at: datetime | None, started_at: datetime | None, now: datetime) -> int | None:
    if queued_at is None:
        return None
    end = started_at or now
    if queued_at.tzinfo is None:
        queued_at = queued_at.replace(tzinfo=UTC)
    if end.tzinfo is None:
        end = end.replace(tzinfo=UTC)
    return max(int((end - queued_at).total_seconds()), 0)


def _labels_from_text(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value if item]
    if not value:
        return []
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return []
    if isinstance(parsed, list):
        return [str(item) for item in parsed if item]
    return []


def _job_from_fact(fact: CINpuJobFact, now: datetime) -> RunnerJob:
    labels = fact.runner_labels if isinstance(fact.runner_labels, list) else _labels_from_text(fact.runner_labels)
    labels = [str(label) for label in labels if label]
    target_clusters, chip_types = match_job_targets(labels, fact.repository)
    return RunnerJob(
        job_id=int(fact.job_id),
        run_id=int(fact.run_id) if fact.run_id else None,
        repository=fact.repository,
        pool=fact.pool,
        workflow_name=fact.workflow_name,
        job_name=fact.job_name,
        status=fact.status,
        conclusion=fact.conclusion,
        runner_labels=labels,
        hardware=fact.accelerator_model,
        queued_at=_iso(fact.queued_at),
        waiting_seconds=_waiting_seconds(fact.queued_at, fact.started_at, now),
        started_at=_iso(fact.started_at),
        completed_at=_iso(fact.completed_at),
        job_url=fact.job_url,
        target_clusters=target_clusters,
        chip_types=chip_types,
    )


def _job_from_ci_job(
    job: CIJob,
    *,
    repository: str | None,
    pool: str | None,
) -> RunnerJob:
    labels = _labels_from_text(job.runner_labels)
    target_clusters, chip_types = match_job_targets(labels, repository)
    return RunnerJob(
        job_id=int(job.job_id),
        run_id=int(job.run_id) if job.run_id else None,
        repository=repository,
        pool=pool,
        workflow_name=job.workflow_name,
        job_name=job.job_name,
        status=job.status,
        conclusion=job.conclusion,
        runner_name=job.runner_name,
        runner_labels=labels,
        hardware=job.hardware,
        started_at=_iso(job.started_at),
        completed_at=_iso(job.completed_at),
        duration_seconds=job.duration_seconds,
        job_url=job.logs_url,
        target_clusters=target_clusters,
        chip_types=chip_types,
    )


async def list_job_feed(
    db: AsyncSession,
    *,
    status: str = "queued",
    repository: str | None = None,
    pool: str | None = None,
    limit: int = 50,
) -> list[RunnerJob]:
    """Return facts first, then active CI jobs not yet present in the facts.

    The NPU fact table is the preferred source because it carries repository,
    labels and queue timestamps. Some repositories/jobs have not been
    normalized into facts yet, so active rows from ``ci_jobs`` are used as a
    fallback instead of showing an empty queue.
    """

    now = datetime.now(UTC)
    facts_stmt = select(CINpuJobFact)
    if status and status != "all":
        facts_stmt = facts_stmt.where(CINpuJobFact.status == status)
    else:
        facts_stmt = facts_stmt.where(CINpuJobFact.status.in_(_ACTIVE_STATUSES + ("completed",)))
    if repository:
        facts_stmt = facts_stmt.where(CINpuJobFact.repository.ilike(f"%{repository}%"))
    if pool:
        facts_stmt = facts_stmt.where(CINpuJobFact.pool.ilike(f"%{pool}%"))
    if status == "queued":
        facts_stmt = facts_stmt.order_by(CINpuJobFact.queued_at.is_(None), CINpuJobFact.queued_at.asc())
    else:
        facts_stmt = facts_stmt.order_by(CINpuJobFact.started_at.desc(), CINpuJobFact.queued_at.desc())
    facts = list((await db.execute(facts_stmt.limit(limit))).scalars().all())
    result = [_job_from_fact(fact, now) for fact in facts]
    seen = {job.job_id for job in result}

    if len(result) >= limit:
        return result

    ci_stmt = select(CIJob)
    if status and status != "all":
        ci_stmt = ci_stmt.where(CIJob.status == status)
    else:
        ci_stmt = ci_stmt.where(CIJob.status.in_(_ACTIVE_STATUSES))
    if status == "queued":
        ci_stmt = ci_stmt.order_by(CIJob.started_at.is_(None), CIJob.started_at.asc(), CIJob.job_id.asc())
    else:
        ci_stmt = ci_stmt.order_by(CIJob.started_at.desc(), CIJob.job_id.desc())
    ci_jobs = list((await db.execute(ci_stmt.limit(limit * 3))).scalars().all())
    ci_jobs = [job for job in ci_jobs if int(job.job_id) not in seen]
    if ci_jobs:
        fact_meta = {
            int(row.job_id): row
            for row in (
                await db.execute(
                    select(CINpuJobFact).where(CINpuJobFact.job_id.in_([int(job.job_id) for job in ci_jobs]))
                )
            ).scalars().all()
        }
    else:
        fact_meta = {}
    for job in ci_jobs:
        if len(result) >= limit:
            break
        fact = fact_meta.get(int(job.job_id))
        repository_name = fact.repository if fact else None
        pool_name = fact.pool if fact else None
        if repository and (not repository_name or repository.lower() not in repository_name.lower()):
            continue
        if pool and (not pool_name or pool.lower() not in pool_name.lower()):
            continue
        result.append(_job_from_ci_job(job, repository=repository_name, pool=pool_name))
    return result


async def list_queued_jobs(db: AsyncSession, *, limit: int = 1000) -> list[dict[str, Any]]:
    jobs = await list_job_feed(db, status="queued", limit=limit)
    return [job.model_dump() for job in jobs]
