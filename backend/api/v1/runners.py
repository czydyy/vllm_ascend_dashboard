"""Read-only runner monitoring API."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime

from fastapi import APIRouter, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import CurrentAdminUser, CurrentUser, DbSession
from contracts.schemas import (
    RunnerAlertResponse,
    RunnerCapacityResponse,
    RunnerDataQualityResponse,
    RunnerInstanceListResponse,
    RunnerJob,
    RunnerOverviewResponse,
    RunnerPoolListResponse,
    RunnerSnapshotResponse,
    RunnerTrendResponse,
)
from infrastructure.persistence.models import CIJob, KubernetesClusterConfig
from resource_dashboard.cluster_inventory import load_inventory
from runner_monitoring.alerts import evaluate_alerts
from runner_monitoring.capacity import evaluate_capacity
from runner_monitoring.diagnostics import collect_crd_samples
from runner_monitoring.jobs import list_job_feed, list_queued_jobs
from runner_monitoring.quality import evaluate_data_quality
from runner_monitoring.service import RunnerMonitoringService
from runner_monitoring.snapshots import capture_snapshot, query_trend

router = APIRouter()


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.isoformat()


async def _enabled_clusters(db: AsyncSession) -> list[KubernetesClusterConfig]:
    stmt = (
        select(KubernetesClusterConfig)
        .where(KubernetesClusterConfig.enabled.is_(True))
        .order_by(
            KubernetesClusterConfig.display_order.asc(),
            KubernetesClusterConfig.name.asc(),
        )
    )
    return list((await db.execute(stmt)).scalars().all())


@router.get("/overview", response_model=RunnerOverviewResponse)
async def get_runner_overview(db: DbSession, current_user: CurrentUser):
    """Aggregate live runner health by cluster and resource pool."""

    clusters = await _enabled_clusters(db)
    queued_jobs = await list_queued_jobs(db)
    return await RunnerMonitoringService().overview(db, clusters, queued_jobs=queued_jobs)


@router.get("/alerts", response_model=RunnerAlertResponse)
async def list_runner_alerts(db: DbSession, current_user: CurrentUser):
    """Evaluate live runner, collection and queue facts into anomalies."""

    clusters = await _enabled_clusters(db)
    live = await RunnerMonitoringService().collect(db, clusters)
    queued_jobs = await list_queued_jobs(db)
    return evaluate_alerts(
        live["instances"],
        live["errors"],
        queued_jobs,
        live["clusters"],
    )


@router.get("/pools", response_model=RunnerPoolListResponse)
async def list_runner_pools(db: DbSession, current_user: CurrentUser):
    """Merge repository route inventory with live runner counts."""

    clusters = await _enabled_clusters(db)
    queued_jobs = await list_queued_jobs(db)
    return await RunnerMonitoringService().repository_pools(
        db,
        clusters,
        queued_jobs=queued_jobs,
    )


@router.get("/instances", response_model=RunnerInstanceListResponse)
async def list_runner_instances(
    db: DbSession,
    current_user: CurrentUser,
    status: str | None = Query(None, description="idle / busy / pending / offline / completed / unknown"),
    cluster: str | None = Query(None),
    repository: str | None = Query(None),
    label: str | None = Query(None),
    q: str | None = Query(None, description="Runner、节点、资源池、仓库或 Job 关键字"),
):
    """Collect live ephemeral runner instances from enabled clusters."""

    clusters = await _enabled_clusters(db)
    return await RunnerMonitoringService().list_instances(
        db,
        clusters,
        status=status,
        cluster_name=cluster,
        repository=repository,
        label=label,
        q=q,
    )


@router.get("/jobs", response_model=list[RunnerJob])
async def list_runner_job_feed(
    db: DbSession,
    current_user: CurrentUser,
    status: str = Query("queued", description="queued / in_progress / completed / all"),
    repository: str | None = Query(None),
    pool: str | None = Query(None),
    limit: int = Query(50, ge=1, le=500),
):
    """Queued or running CI jobs from facts, with active CI jobs as fallback."""

    return await list_job_feed(
        db,
        status=status,
        repository=repository,
        pool=pool,
        limit=limit,
    )


@router.get("/instances/{runner_name}/jobs", response_model=list[RunnerJob])
async def list_runner_jobs(
    db: DbSession,
    current_user: CurrentUser,
    runner_name: str,
    limit: int = Query(20, ge=1, le=100),
):
    """Recent CI jobs observed on a runner name, newest first."""

    stmt = (
        select(CIJob)
        .where(CIJob.runner_name == runner_name)
        .order_by(CIJob.started_at.desc())
        .limit(limit)
    )
    jobs = list((await db.execute(stmt)).scalars().all())
    return [
        RunnerJob(
            job_id=int(job.job_id),
            run_id=int(job.run_id) if job.run_id else None,
            workflow_name=job.workflow_name,
            job_name=job.job_name,
            status=job.status,
            conclusion=job.conclusion,
            runner_name=job.runner_name,
            hardware=job.hardware,
            started_at=_iso(job.started_at),
            completed_at=_iso(job.completed_at),
            duration_seconds=job.duration_seconds,
            job_url=job.logs_url,
        )
        for job in jobs
    ]


@router.post("/snapshots", response_model=RunnerSnapshotResponse)
async def capture_runner_snapshot(db: DbSession, current_user: CurrentAdminUser):
    """Capture one runner health aggregate snapshot."""

    return await capture_snapshot(db)


@router.post("/refresh", response_model=RunnerSnapshotResponse)
async def refresh_runner_collection(db: DbSession, current_user: CurrentAdminUser):
    """Force a live collection and persist both cluster payloads and trend rows."""

    return await capture_snapshot(db, force=True)


@router.get("/trend", response_model=RunnerTrendResponse)
async def get_runner_trend(
    db: DbSession,
    current_user: CurrentUser,
    hours: int = Query(24, ge=1, le=24 * 30),
    repository: str | None = Query(None),
):
    """Return aggregated runner health trend points."""

    return await query_trend(db, hours=hours, repository=repository)


@router.get("/capacity", response_model=RunnerCapacityResponse)
async def get_runner_capacity(db: DbSession, current_user: CurrentUser):
    """Recommend capacity actions per repository from inventory and live state."""

    clusters = await _enabled_clusters(db)
    service = RunnerMonitoringService()
    live = await service.collect(db, clusters)
    queued_jobs = await list_queued_jobs(db)

    configured: dict[str, int] = defaultdict(int)
    for pool in live["pools"]:
        repository = str(pool.get("repository") or "")
        maximum = int(pool.get("max_runners") or 0)
        if repository and maximum > 0:
            configured[repository] += maximum
    for route in load_inventory().get("repositories") or []:
        repository = str(route.get("repository") or "")
        if repository and configured.get(repository, 0) == 0:
            configured[repository] += int(route.get("runner_count") or 0)
    return evaluate_capacity(live["instances"], queued_jobs, configured)


@router.get("/diagnostics/crd-sample")
async def get_runner_crd_sample(db: DbSession, current_user: CurrentAdminUser):
    """Return sanitized ARC CRD samples for field calibration."""

    clusters = await _enabled_clusters(db)
    return await collect_crd_samples(clusters)


@router.get("/data-quality", response_model=RunnerDataQualityResponse)
async def get_runner_data_quality(db: DbSession, current_user: CurrentUser):
    """Expose collection coverage and field completeness for runner data."""

    clusters = await _enabled_clusters(db)
    live = await RunnerMonitoringService().collect(db, clusters)
    return evaluate_data_quality(
        live["instances"],
        live["errors"],
        len(clusters),
        live["clusters"],
    )
