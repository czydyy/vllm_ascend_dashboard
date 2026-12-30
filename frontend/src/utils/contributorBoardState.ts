import type { QuadrantPoint, SyncRecord } from '../services/contributorBoard'
import { contributorViews, type ContributorView } from './contributorViews'

export function contributorPath(id: ContributorView['id'], repo?: string) {
  const view = contributorViews.find(item => item.id === id)!
  return view.path + (repo ? '?' + new URLSearchParams({ repo }) : '')
}

export function legacyContributorLocation(view: ContributorView, search: string) {
  const query = new URLSearchParams(search)
  if (!query.has('tab')) return null
  const tab = query.get('tab')
  const page = view.id === 'quadrant'
    ? contributorViews.find(item => item.id === (tab === 'ai-report' ? 'reports' : tab)) ?? view
    : view
  query.delete('tab')
  return { pathname: page.path, search: query.toString() }
}

export function contributorDetailPath(login: string, repo?: string) {
  return contributorViews[0].path + '/detail/' + encodeURIComponent(login)
    + (repo ? '?' + new URLSearchParams({ repo }) : '')
}

const verticalMetrics: Record<string, string> = {
  review_ratio: '评审占比',
  review_rate: '评审参与率',
  error_score: '出错评分',
  review_count: '检视次数',
  merged_pr_count: '合并 PR 数',
  code_additions: '新增行数',
  low_activity_score: '低活跃度分',
}

export interface DistributionAxis {
  key: string
  label: string
  labels: Record<string, string>
}

export function distributionAxis(data?: {
  y_axis_type: string
  quad_y?: number
  points?: Pick<QuadrantPoint, 'y_axis_type' | 'y_value' | 'quadrant'>[]
}): DistributionAxis {
  const key = data?.y_axis_type || data?.points?.[0]?.y_axis_type || ''
  const label = verticalMetrics[key]
  if (!label || typeof label !== 'string') return {
    key, label: '纵轴指标',
    labels: { INCENTIVE: '核心区', IMPROVE: '成长区', ENCOURAGE: '参与区', REPLACE: '观察区' },
  }

  // Legacy error/low-activity axes and the current review ratio can have opposite directions.
  // Respect the server's quadrant assignment and actual divider, including for reversed axes.
  const divider = data?.quad_y
  const directions = new Set<boolean>()
  if (data?.points && divider != null) {
    for (const point of data.points) {
      if (!Number.isFinite(point.y_value) || point.y_value === divider) continue
      const incentiveSide = point.quadrant === 'INCENTIVE' || point.quadrant === 'ENCOURAGE'
      directions.add(incentiveSide === (point.y_value > divider))
    }
  }
  const highForIncentive = directions.size === 1
    ? directions.has(true)
    : key !== 'error_score' && key !== 'low_activity_score'
  const first = label + (highForIncentive ? '高' : '低')
  const second = label + (highForIncentive ? '低' : '高')
  return {
    key, label,
    labels: {
      INCENTIVE: '高贡献 · ' + first,
      IMPROVE: '高贡献 · ' + second,
      ENCOURAGE: '低贡献 · ' + first,
      REPLACE: '低贡献 · ' + second,
    },
  }
}

export type SortRule = { field: string; order: 'asc' | 'desc' }

export interface RankingFilters {
  repo?: string
  role: 'author' | 'reviewer'
  days: number
  tier: string
  search: string
  sort: SortRule[]
  page: number
  size: number
}

export const defaultRanking: RankingFilters = {
  role: 'author', days: 30, tier: '', search: '',
  sort: [{ field: 'score', order: 'desc' }],
  page: 1, size: 20,
}

export function changeRanking(filters: RankingFilters, patch: Partial<RankingFilters>): RankingFilters {
  return { ...filters, page: 1, ...patch }
}

// API orders the complete result before pagination. Keep CSV and table queries identical.
export function rankingRequest(filters: RankingFilters, offset = (filters.page - 1) * filters.size) {
  return {
    repo_name: filters.repo,
    sort_by: filters.sort[0]?.field ?? 'score',
    sort_order: filters.sort[0]?.order ?? 'desc',
    sort_rules: filters.sort,
    offset,
    quadrant: filters.tier || undefined,
    days: filters.days,
    search: filters.search || undefined,
  }
}

export function isSyncActive(status?: string) {
  return status === 'pending' || status === 'running' || status === 'cancelling'
}

export function syncPollInterval(record?: { status: string; progress_percent: number }) {
  if (!record || !isSyncActive(record.status)) return false
  return record.progress_percent < 20 ? 3_000 : record.progress_percent < 80 ? 5_000 : 10_000
}

// Preserve calendar dates (the API uses dates, not timestamps) and the original write scope.
export function syncRetryRequest(record: Pick<SyncRecord, 'repo_name' | 'since_date' | 'until_date' | 'sync_type'>) {
  const { repo_name, since_date, until_date, sync_type } = record
  if (sync_type === 'daily_backfill') {
    return { action: 'backfill' as const, params: { repo_name, since_date, until_date } }
  }
  // Scheduled jobs use private per-repository cursors. A manual sync without dates would rebuild everything.
  if (sync_type !== 'full' && (!['incremental', 'range'].includes(sync_type) || !since_date)) return null
  if (sync_type === 'range' && !until_date) return null
  return {
    action: 'sync' as const,
    params: {
      fullResync: sync_type === 'full',
      repoName: repo_name || undefined,
      sinceDate: since_date || undefined,
      untilDate: until_date || undefined,
    },
  }
}
