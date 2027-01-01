import api from './api'

export interface PullRequestResponse {
  id: number
  pr_number: number
  owner: string
  repo: string
  title: string
  author: string
  author_avatar_url: string | null
  html_url: string | null
  state: string
  is_draft: boolean | null
  labels: string[]
  head_branch: string | null
  head_sha: string | null
  base_branch: string | null
  additions: number
  deletions: number
  changed_files: number
  pipeline_stage: string | null
  review_status: string | null
  reviewers: { login: string; avatar_url: string; state: string }[]
  ci_status: string | null
  ci_workflow_run_id: number | null
  first_review_at: string | null
  first_approved_at: string | null
  ci_started_at: string | null
  ci_completed_at: string | null
  merged_at: string | null
  closed_at: string | null
  created_at: string
  updated_at: string | null
  data: unknown
  planned_npu: number
  allocated_npu: number
  npu_demand: number
  pending_npu_jobs: number
  time_to_first_review_hours: number | null
  time_to_merge_hours: number | null
  time_to_ci_hours: number | null
  ci_duration_hours: number | null
  time_to_approval_hours: number | null
}

export interface PRPipelinePercentileMetric {
  p50: number | null
  p90: number | null
  avg: number | null
  count: number
}

export interface PRPipelineMetrics {
  first_response_hours: PRPipelinePercentileMetric
  review_to_approval_hours: PRPipelinePercentileMetric
  ci_duration_hours: PRPipelinePercentileMetric
  merge_hours: PRPipelinePercentileMetric
  total_cycle_hours: PRPipelinePercentileMetric
  merge_rate: number
  backlog_index: number
  survival_distribution: {
    day: number
    hours_threshold: number
    cumulative_percent: number
    count: number
  }[]
  slowest_prs: {
    pr_number: number
    title: string
    author: string
    author_avatar_url: string | null
    html_url: string | null
    hours: number
  }[]
}

export interface PRPipelineContributor {
  username: string
  avatar_url: string | null
  avatar_base64: string | null
  type: string
  company: string | null
  pr_count: number
  review_count: number
  lines_added: number
  lines_removed: number
  avg_first_response_hours: number | null
  merged_count: number
  open_count?: number
}

export interface PRPipelineContributorsResponse {
  total: number
  items: PRPipelineContributor[]
}

export interface PRPipelineListResponse {
  total: number
  items: PullRequestResponse[]
  page: number
  page_size: number
}

export type PRScope = {
  base_branch?: string[]
} & (
  | { start_date: string; end_date: string; all_time?: never }
  | { all_time: true; start_date?: never; end_date?: never }
)

export type PRListParams = {
  scope?: PRScope
  date_basis?: 'created' | 'merged' | 'closed'
  date_from?: string
  state?: string
  pipeline_stage?: string
  author?: string
  review_status?: string
  ci_status?: string
  is_draft?: boolean
  label?: string
  search?: string
  sort_by?: string
  sort_order?: string
  page?: number
  page_size?: number
}

async function readPipeline<T>(path: string, params: object, signal: AbortSignal, limited = false): Promise<T> {
  // FastAPI accepts repeated base_branch keys. Keep slashes and commas in branch names intact.
  const timeout = AbortSignal.timeout(15_000)
  const prefix = limited ? '/community/pull-requests' : '/pr-pipeline'
  const response = await api.get<T>(`${prefix}/${path}`, {
    params,
    paramsSerializer: { indexes: null },
    signal: AbortSignal.any([signal, timeout]),
  })
  return response.data
}

export async function getBranches(signal: AbortSignal, limited = false) {
  const branches = await readPipeline<string[]>('branches', {}, signal, limited)
  return { branches }
}

export interface PRActivity {
  created: number
  merged: number
  closed: number
}

export type PRWorkReason =
  | 'first_review'
  | 'reviewing'
  | 'changes'
  | 'ci_failed'
  | 'ci_running'
  | 'ci_unknown'
  | 'conflict'
  | 'verify'

export type PRWorkSort = 'updated_desc' | 'created_desc' | 'created_asc'

export interface PRWorkItem {
  pr_number: number
  title: string
  author: string
  base_branch: string | null
  created_at: string
  updated_at?: string | null
  has_conflict?: boolean
  reasons: PRWorkReason[]
}

export interface PRWorkQueue {
  open_count: number
  draft_count: number
  total: number
  matched: number
  counts: Record<PRWorkReason, number>
  items: PRWorkItem[]
}

export type PRWorkQueueParams = {
  base_branch?: string[]
  reason?: PRWorkReason
  sort_by?: PRWorkSort
  search?: string
  active_days?: number
  exclude_conflicts?: boolean
  page?: number
  page_size?: number
}

export const getActivity = (scope: PRScope, signal: AbortSignal, limited = false) =>
  readPipeline<PRActivity>('activity', scope, signal, limited)

export const getWorkQueue = (params: PRWorkQueueParams, signal: AbortSignal, limited = false) =>
  readPipeline<PRWorkQueue>('work-queue', params, signal, limited)

export const getList = ({ scope, ...params }: PRListParams, signal: AbortSignal) =>
  readPipeline<PRPipelineListResponse>('list', { ...params, ...scope }, signal)

export const getMetrics = (scope: PRScope, signal: AbortSignal) =>
  readPipeline<PRPipelineMetrics>('metrics', scope, signal)

export const getContributors = (
  scope: number | PRScope,
  signal: AbortSignal,
  type: string,
  skip: number,
  limit: number,
  company?: string,
  sortBy?: string,
) => readPipeline<PRPipelineContributorsResponse>('contributors', {
  ...(typeof scope === 'number' ? { days: scope } : scope),
  type, skip, limit, company, sort_by: sortBy,
}, signal)

export const getPRDetail = async (prNumber: number): Promise<PullRequestResponse> => {
  const response = await api.get<PullRequestResponse>(`/pr-pipeline/${prNumber}`)
  return response.data
}
