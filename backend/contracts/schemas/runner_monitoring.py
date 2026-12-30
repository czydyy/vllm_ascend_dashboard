"""Read-only runner monitoring schemas."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class RunnerCurrentJob(BaseModel):
    job_id: int | None = None
    run_id: int | None = None
    repository: str | None = None
    workflow_name: str | None = None
    job_name: str | None = None
    job_url: str | None = None
    run_url: str | None = None
    started_at: str | None = None


class RunnerClusterHealth(BaseModel):
    """Per-cluster collection outcome, including stale-cache fallback."""

    cluster_name: str
    status: str = "ok"  # ok | partial | stale | failed
    live: bool = True
    stale: bool = False
    instance_count: int = 0
    pool_count: int = 0
    last_attempt_at: str | None = None
    last_success_at: str | None = None
    duration_ms: int = 0
    consecutive_failures: int = 0
    error: str | None = None
    warnings: list[str] = Field(default_factory=list)


class RunnerInstance(BaseModel):
    runner_id: str
    runner_name: str
    runner_resource_name: str | None = None
    pool_id: str | None = None
    pool_name: str | None = None
    scale_set_name: str | None = None
    repository: str | None = None
    runner_group: str | None = None
    cluster_name: str
    namespace: str | None = None
    status: str = "unknown"
    queue_state: str = "unknown"
    phase: str | None = None
    ready: bool = False
    reason: str | None = None
    message: str | None = None
    pod_name: str | None = None
    pod_phase: str | None = None
    pod_reason: str | None = None
    pod_message: str | None = None
    pod_ip: str | None = None
    host_ip: str | None = None
    node_name: str | None = None
    node_selector: dict[str, str] = Field(default_factory=dict)
    scheduling_reason: str | None = None
    scheduling_message: str | None = None
    pod_started_at: str | None = None
    pod_created_at: str | None = None
    scheduled_at: str | None = None
    pod_ready: bool = False
    container_waiting_reasons: list[str] = Field(default_factory=list)
    runner_labels: list[str] = Field(default_factory=list)
    current_job: RunnerCurrentJob | None = None
    pending_seconds: int | None = None
    last_seen_at: str | None = None
    observed_at: str | None = None
    created_at: str | None = None


class RunnerInstanceListResponse(BaseModel):
    generated_at: str
    instances: list[RunnerInstance] = Field(default_factory=list)
    totals: dict[str, int] = Field(default_factory=dict)
    errors: list[dict[str, Any]] = Field(default_factory=list)
    cluster_health: list[RunnerClusterHealth] = Field(default_factory=list)


class RunnerJob(BaseModel):
    job_id: int
    run_id: int | None = None
    repository: str | None = None
    pool: str | None = None
    workflow_name: str | None = None
    job_name: str | None = None
    status: str | None = None
    conclusion: str | None = None
    runner_name: str | None = None
    runner_labels: list[str] = Field(default_factory=list)
    hardware: str | None = None
    queued_at: str | None = None
    waiting_seconds: int | None = None
    started_at: str | None = None
    completed_at: str | None = None
    duration_seconds: int | None = None
    job_url: str | None = None
    target_clusters: list[str] = Field(default_factory=list)
    chip_types: list[str] = Field(default_factory=list)


class RunnerGroupSummary(BaseModel):
    name: str
    total: int = 0
    active: int = 0
    idle: int = 0
    busy: int = 0
    pending: int = 0
    offline: int = 0
    completed: int = 0
    unknown: int = 0
    queued_jobs: int = 0
    utilization: float = 0


class RunnerOverviewResponse(BaseModel):
    generated_at: str
    totals: dict[str, int] = Field(default_factory=dict)
    by_cluster: list[RunnerGroupSummary] = Field(default_factory=list)
    by_pool: list[RunnerGroupSummary] = Field(default_factory=list)
    top_busy_pools: list[RunnerGroupSummary] = Field(default_factory=list)
    top_queue_pools: list[RunnerGroupSummary] = Field(default_factory=list)
    errors: list[dict[str, Any]] = Field(default_factory=list)
    cluster_health: list[RunnerClusterHealth] = Field(default_factory=list)


class RunnerScaleSetSummary(BaseModel):
    pool_id: str
    pool_name: str
    scale_set_name: str | None = None
    cluster_name: str
    namespace: str | None = None
    phase: str | None = None
    repository: str | None = None
    runner_group: str | None = None
    labels: list[str] = Field(default_factory=list)
    min_runners: int = 0
    max_runners: int = 0
    total: int = 0
    active: int = 0
    idle: int = 0
    busy: int = 0
    pending: int = 0
    offline: int = 0
    completed: int = 0
    unknown: int = 0
    utilization: float = 0


class RunnerRepositoryPool(BaseModel):
    repository: str
    routes: int = 0
    configured_runners: int = 0
    configured_min: int = 0
    target_clusters: list[str] = Field(default_factory=list)
    chip_types: list[str] = Field(default_factory=list)
    live_total: int = 0
    active: int = 0
    idle: int = 0
    busy: int = 0
    pending: int = 0
    offline: int = 0
    completed: int = 0
    unknown: int = 0
    queued_jobs: int = 0
    utilization: float = 0
    scale_sets: list[RunnerScaleSetSummary] = Field(default_factory=list)


class RunnerPoolListResponse(BaseModel):
    generated_at: str
    pools: list[RunnerRepositoryPool] = Field(default_factory=list)
    errors: list[dict[str, Any]] = Field(default_factory=list)


class RunnerAlert(BaseModel):
    id: str
    rule: str
    severity: str
    title: str
    detail: str
    repository: str | None = None
    cluster_name: str | None = None
    pool: str | None = None
    count: int = 0
    action_url: str | None = None
    last_success_at: str | None = None


class RunnerAlertResponse(BaseModel):
    generated_at: str
    totals: dict[str, int] = Field(default_factory=dict)
    alerts: list[RunnerAlert] = Field(default_factory=list)


class RunnerTrendPoint(BaseModel):
    captured_at: str
    live_total: int = 0
    idle: int = 0
    busy: int = 0
    pending: int = 0
    offline: int = 0
    completed: int = 0
    unknown: int = 0
    queued_jobs: int = 0
    utilization: float = 0


class RunnerTrendResponse(BaseModel):
    generated_at: str
    hours: int = 24
    repository: str | None = None
    points: list[RunnerTrendPoint] = Field(default_factory=list)


class RunnerSnapshotResponse(BaseModel):
    captured_at: str
    repositories: int = 0
    errors: list[dict[str, Any]] = Field(default_factory=list)
    clusters: list[RunnerClusterHealth] = Field(default_factory=list)


class RunnerCapacityItem(BaseModel):
    repository: str
    configured_runners: int = 0
    live_total: int = 0
    active: int = 0
    idle: int = 0
    busy: int = 0
    pending: int = 0
    offline: int = 0
    completed: int = 0
    unknown: int = 0
    queued_jobs: int = 0
    utilization: float = 0
    severity: str = "ok"
    recommendation: str = ""


class RunnerCapacityResponse(BaseModel):
    generated_at: str
    totals: dict[str, int] = Field(default_factory=dict)
    items: list[RunnerCapacityItem] = Field(default_factory=list)


class RunnerDataQualityResponse(BaseModel):
    generated_at: str
    clusters_total: int = 0
    clusters_ok: int = 0
    clusters_failed: int = 0
    runners_total: int = 0
    runner_name_rate: float = 0
    status_known_rate: float = 0
    pool_name_rate: float = 0
    node_name_rate: float = 0
    repository_rate: float = 0
    current_job_rate: float = 0
    job_link_rate: float = 0
    repository_match_rate: float = 0
    stale_clusters: int = 0
    failed_clusters: int = 0
    cluster_health: list[RunnerClusterHealth] = Field(default_factory=list)
    errors: list[dict[str, Any]] = Field(default_factory=list)
