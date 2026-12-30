import api from './api'

const RUNNER_REQUEST_TIMEOUT = 120_000

export interface RunnerClusterHealth {
  cluster_name: string
  status: 'ok' | 'partial' | 'stale' | 'failed' | string
  live: boolean
  stale: boolean
  instance_count: number
  pool_count: number
  last_attempt_at?: string | null
  last_success_at?: string | null
  duration_ms: number
  consecutive_failures: number
  error?: string | null
  warnings: string[]
}

export interface RunnerCurrentJob {
  job_id?: number | null
  run_id?: number | null
  repository?: string | null
  workflow_name?: string | null
  job_name?: string | null
  job_url?: string | null
  run_url?: string | null
  started_at?: string | null
}

export interface RunnerInstance {
  runner_id: string
  runner_name: string
  runner_resource_name?: string | null
  pool_id?: string | null
  pool_name?: string | null
  scale_set_name?: string | null
  repository?: string | null
  runner_group?: string | null
  cluster_name: string
  namespace?: string | null
  status: 'idle' | 'busy' | 'pending' | 'offline' | 'completed' | 'unknown' | string
  queue_state?: string | null
  phase?: string | null
  ready?: boolean
  reason?: string | null
  message?: string | null
  pod_name?: string | null
  pod_phase?: string | null
  pod_reason?: string | null
  pod_message?: string | null
  pod_ip?: string | null
  host_ip?: string | null
  node_name?: string | null
  node_selector?: Record<string, string>
  scheduling_reason?: string | null
  scheduling_message?: string | null
  pod_started_at?: string | null
  pod_created_at?: string | null
  scheduled_at?: string | null
  pod_ready?: boolean
  container_waiting_reasons?: string[]
  runner_labels: string[]
  current_job?: RunnerCurrentJob | null
  pending_seconds?: number | null
  last_seen_at?: string | null
  observed_at?: string | null
  created_at?: string | null
}

export interface RunnerInstanceListResponse {
  generated_at: string
  instances: RunnerInstance[]
  totals: Record<string, number>
  errors: Array<Record<string, unknown> & { cluster_name: string; error: string }>
  cluster_health: RunnerClusterHealth[]
}

export interface RunnerJob {
  job_id: number
  run_id?: number | null
  repository?: string | null
  pool?: string | null
  workflow_name?: string | null
  job_name?: string | null
  status?: string | null
  conclusion?: string | null
  runner_name?: string | null
  runner_labels?: string[]
  hardware?: string | null
  queued_at?: string | null
  waiting_seconds?: number | null
  started_at?: string | null
  completed_at?: string | null
  duration_seconds?: number | null
  job_url?: string | null
  target_clusters?: string[]
  chip_types?: string[]
}

export interface RunnerInstanceFilters {
  status?: string
  cluster?: string
  repository?: string
  label?: string
  q?: string
}

export const listRunnerInstances = async (filters: RunnerInstanceFilters = {}) => {
  const response = await api.get<RunnerInstanceListResponse>('/runners/instances', {
    params: Object.fromEntries(Object.entries(filters).filter(([, value]) => Boolean(value))),
    timeout: RUNNER_REQUEST_TIMEOUT,
  })
  return response.data
}

export const listRunnerJobs = async (runnerName: string, limit = 20) => {
  const response = await api.get<RunnerJob[]>(
    `/runners/instances/${encodeURIComponent(runnerName)}/jobs`,
    { params: { limit }, timeout: RUNNER_REQUEST_TIMEOUT },
  )
  return response.data
}

export interface RunnerGroupSummary {
  name: string
  total: number
  active: number
  idle: number
  busy: number
  pending: number
  offline: number
  completed: number
  unknown: number
  queued_jobs: number
  utilization: number
}

export interface RunnerOverviewResponse {
  generated_at: string
  totals: Record<string, number>
  by_cluster: RunnerGroupSummary[]
  by_pool: RunnerGroupSummary[]
  top_busy_pools: RunnerGroupSummary[]
  top_queue_pools: RunnerGroupSummary[]
  errors: Array<Record<string, unknown> & { cluster_name: string; error: string }>
  cluster_health: RunnerClusterHealth[]
}

export const getRunnerOverview = async () => {
  const response = await api.get<RunnerOverviewResponse>('/runners/overview', {
    timeout: RUNNER_REQUEST_TIMEOUT,
  })
  return response.data
}

export interface RunnerJobFilters {
  status?: string
  repository?: string
  pool?: string
  limit?: number
}

export const listRunnerJobFeed = async (filters: RunnerJobFilters = {}) => {
  const response = await api.get<RunnerJob[]>('/runners/jobs', {
    params: Object.fromEntries(
      Object.entries(filters).filter(([, value]) => value !== undefined && value !== ''),
    ),
    timeout: RUNNER_REQUEST_TIMEOUT,
  })
  return response.data
}

export interface RunnerScaleSetSummary {
  pool_id: string
  pool_name: string
  scale_set_name?: string | null
  cluster_name: string
  namespace?: string | null
  phase?: string | null
  repository?: string | null
  runner_group?: string | null
  labels: string[]
  min_runners: number
  max_runners: number
  total: number
  active: number
  idle: number
  busy: number
  pending: number
  offline: number
  completed: number
  unknown: number
  utilization: number
}

export interface RunnerRepositoryPool {
  repository: string
  routes: number
  configured_runners: number
  configured_min: number
  target_clusters: string[]
  chip_types: string[]
  live_total: number
  active: number
  idle: number
  busy: number
  pending: number
  offline: number
  completed: number
  unknown: number
  queued_jobs: number
  utilization: number
  scale_sets: RunnerScaleSetSummary[]
}

export interface RunnerPoolListResponse {
  generated_at: string
  pools: RunnerRepositoryPool[]
  errors: Array<Record<string, unknown> & { cluster_name: string; error: string }>
}

export const getRunnerPools = async () => {
  const response = await api.get<RunnerPoolListResponse>('/runners/pools', {
    timeout: RUNNER_REQUEST_TIMEOUT,
  })
  return response.data
}

export interface RunnerAlert {
  id: string
  rule: string
  severity: 'critical' | 'warning' | 'info' | string
  title: string
  detail: string
  repository?: string | null
  cluster_name?: string | null
  pool?: string | null
  count: number
  action_url?: string | null
  last_success_at?: string | null
}

export interface RunnerAlertResponse {
  generated_at: string
  totals: Record<string, number>
  alerts: RunnerAlert[]
}

export const getRunnerAlerts = async () => {
  const response = await api.get<RunnerAlertResponse>('/runners/alerts', {
    timeout: RUNNER_REQUEST_TIMEOUT,
  })
  return response.data
}

export interface RunnerTrendPoint {
  captured_at: string
  live_total: number
  idle: number
  busy: number
  pending: number
  offline: number
  completed: number
  unknown: number
  queued_jobs: number
  utilization: number
}

export interface RunnerTrendResponse {
  generated_at: string
  hours: number
  repository?: string | null
  points: RunnerTrendPoint[]
}

export const getRunnerTrend = async (hours = 24) => {
  const response = await api.get<RunnerTrendResponse>('/runners/trend', {
    params: { hours },
    timeout: RUNNER_REQUEST_TIMEOUT,
  })
  return response.data
}

export interface RunnerCapacityItem {
  repository: string
  configured_runners: number
  live_total: number
  active: number
  idle: number
  busy: number
  pending: number
  offline: number
  completed: number
  unknown: number
  queued_jobs: number
  utilization: number
  severity: 'critical' | 'warning' | 'info' | 'ok' | string
  recommendation: string
}

export interface RunnerCapacityResponse {
  generated_at: string
  totals: Record<string, number>
  items: RunnerCapacityItem[]
}

export const getRunnerCapacity = async () => {
  const response = await api.get<RunnerCapacityResponse>('/runners/capacity', {
    timeout: RUNNER_REQUEST_TIMEOUT,
  })
  return response.data
}

export const getRunnerCrdSample = async () => {
  const response = await api.get('/runners/diagnostics/crd-sample', {
    timeout: RUNNER_REQUEST_TIMEOUT,
  })
  return response.data
}

export interface RunnerDataQualityResponse {
  generated_at: string
  clusters_total: number
  clusters_ok: number
  clusters_failed: number
  stale_clusters: number
  failed_clusters: number
  runners_total: number
  runner_name_rate: number
  status_known_rate: number
  pool_name_rate: number
  node_name_rate: number
  repository_rate: number
  current_job_rate: number
  job_link_rate: number
  repository_match_rate: number
  cluster_health: RunnerClusterHealth[]
  errors: Array<Record<string, unknown> & { cluster_name: string; error: string }>
}

export const getRunnerDataQuality = async () => {
  const response = await api.get<RunnerDataQualityResponse>('/runners/data-quality', {
    timeout: RUNNER_REQUEST_TIMEOUT,
  })
  return response.data
}

export const refreshRunnerCollection = async () => {
  const response = await api.post<{
    captured_at: string
    repositories: number
    errors: Array<Record<string, unknown>>
    clusters: RunnerClusterHealth[]
  }>('/runners/refresh', undefined, { timeout: RUNNER_REQUEST_TIMEOUT })
  return response.data
}
