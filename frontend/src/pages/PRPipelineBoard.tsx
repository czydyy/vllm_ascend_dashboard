import PRPipelineActions, { PRBranchSelect, PRRefreshButton } from '../components/PRPipelineActions'
import { DeliveryOverview, WorkBoard } from './PRWorkQueue'
import { memo, useCallback, useDeferredValue, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { Alert, Button, Card, Table, Tag, Spin, Typography, Avatar, Tooltip, Badge, Select, Input } from 'antd'
import { prStageLabels as STAGE_LABELS, type PRPipelineView } from '../utils/prPipelineViews'
import { LoadingState } from '../components/LoadingFeedback'
import { InfoCircleOutlined, ArrowRightOutlined } from '@ant-design/icons'
import * as hooks from '../hooks/usePRPipeline'
import type { PullRequestResponse, PRPipelineContributor, PRScope } from '../services/prPipeline'
import { prToday, resolvePRFilters, type PRFilters } from '../utils/prPipelineFilters'
import { subscribeDayRollover } from '../hooks/useCurrentDay'
import { useChartPalette, chartTooltipStyle } from '../utils/chartPalette'
import { formatTimezone } from '../utils/timezone'
import './PRPipelineBoard.css'
import { AreaChart, Area, XAxis, YAxis, CartesianGrid, Tooltip as RechartsTooltip, ResponsiveContainer } from 'recharts'

const { Text } = Typography

const ReadFailure = () => (
  <Alert type="error" showIcon message="数据读取失败，请点击右上角的刷新重试" />
)

const PIPELINE_STAGE_COLORS: Record<string, string> = {
  submitted: 'default',
  reviewing: 'processing',
  approved: 'cyan',
  ci_running: 'warning',
  ci_passed: 'success',
  ci_failed: 'error',
  merging: 'blue',
  merged: 'geekblue',
  closed: 'default',
}

const STATE_COLORS: Record<string, string> = {
  open: 'blue',
  merged: 'geekblue',
  closed: 'default',
}

const REVIEW_STATUS_COLORS: Record<string, string> = {
  none: 'default',
  reviewing: 'processing',
  approved: 'success',
  changes_requested: 'warning',
}

const CI_STATUS_COLORS: Record<string, string> = {
  success: 'success',
  failure: 'error',
  in_progress: 'processing',
  queued: 'default',
  cancelled: 'warning',
}

const STAGE_COLUMNS = ['submitted', 'reviewing', 'approved', 'ci_running', 'ci_passed', 'ci_failed', 'merging', 'merged', 'closed'] as const

const METRIC_DEFINITIONS: Record<string, string> = {
  first_response: '首次响应时长：从 PR 创建到首次 Review 的时间',
  review_to_approval: '评审通过时长：从首次 Review 到首次 Approved 的时间',
  ci_duration: 'CI 耗时：从 CI 开始到完成的时间',
  total_cycle: '总周期：从 PR 创建到合并的完整时长（仅已合并 PR）',
  analyzed_pr_count: '统计周期内创建且已合并的 PR，使用创建到合并的完整时长',
  pr_count: '该作者提交的 PR 总数',
  merged_count_contrib: '该作者已合并的 PR 数',
  open_count_contrib: '所选日期创建且目前仍开启的 PR，包含草稿',
  review_count: '对所选创建日期内的 PR 提交的有效评审次数，排除作者本人和机器人',
  reviewer_first: '从 PR 创建到该评审人首次有效评审的平均时长，按 PR 计算，缺失时间不计入',
}

interface DrillDownFilters {
  state?: string
  author?: string
  scope?: PRScope
  date_basis?: 'created' | 'merged' | 'closed'
  pipeline_stage?: string
  review_status?: string
  ci_status?: string
  is_draft?: boolean
  search?: string
}

interface ListTabProps {
  filters: DrillDownFilters
  onFiltersChange: (filters: DrillDownFilters) => void
  page: number
  pageSize: number
  onPageChange: (page: number, pageSize: number) => void
}

const MetricTitle = ({ title, definitionKey }: { title: string; definitionKey?: string }) => {
  if (!definitionKey || !METRIC_DEFINITIONS[definitionKey]) return <>{title}</>
  return (
    <Tooltip title={METRIC_DEFINITIONS[definitionKey]}>
      <span className="pr-metric-title">
        {title}<InfoCircleOutlined />
      </span>
    </Tooltip>
  )
}

const renderPipelineStageTag = (stage: string | null) => {
  if (!stage) return <Tag>—</Tag>
  return <Tag color={PIPELINE_STAGE_COLORS[stage] || 'default'}>{STAGE_LABELS[stage] || stage}</Tag>
}

const STATE_LABELS: Record<string, string> = {
  open: '开启',
  merged: '已合并',
  closed: '已关闭',
}

const REVIEW_STATUS_LABELS: Record<string, string> = {
  none: '无',
  reviewing: '评审中',
  approved: '已通过',
  changes_requested: '要求修改',
}

const CI_STATUS_LABELS: Record<string, string> = {
  success: '通过',
  failure: '失败',
  in_progress: '运行中',
  queued: '排队中',
  cancelled: '已取消',
}

const renderStateTag = (state: string) => <Tag color={STATE_COLORS[state] || 'default'}>{STATE_LABELS[state] || state}</Tag>

const renderReviewStatusTag = (status: string | null) => {
  if (!status) return <Tag>无</Tag>
  return <Tag color={REVIEW_STATUS_COLORS[status] || 'default'}>{REVIEW_STATUS_LABELS[status] || status}</Tag>
}

const renderCIStatusTag = (status: string | null) => {
  if (!status) return <Tag>—</Tag>
  return <Tag color={CI_STATUS_COLORS[status] || 'default'}>{CI_STATUS_LABELS[status] || status}</Tag>
}

const renderAvatar = (
  author: string,
  avatarUrl: string | null,
  avatarBase64?: string | null,
) => {
  return (
    <span className="pr-identity" title={author}>
      <Avatar size={20} src={avatarBase64 || avatarUrl}>
        {author?.[0]?.toUpperCase()}
      </Avatar>
      <span>{author}</span>
    </span>
  )
}

const formatHours = (hours?: number | null) => {
  if (hours === null || hours === undefined) return '—'
  if (hours < 1) return `${Math.round(hours * 60)}m`
  if (hours < 24) return `${Math.round(hours * 10) / 10}h`
  return `${(hours / 24).toFixed(1)}d`
}

type DrillDownProps = {
  onDrillDown: (filters: DrillDownFilters) => void
}

const ListResults = memo(function ListResults({ filters, page, pageSize, onPageChange }: Omit<ListTabProps, 'onFiltersChange'>) {
  const navigate = useNavigate()
  const { data: response, isLoading, isPlaceholderData, isLoadingError } = hooks.usePRPipelineList({
    ...filters,
    page,
    page_size: pageSize,
  })
  // Query notifications are synchronous. Let input and navigation interrupt
  // the expensive row render, including when a fresh response arrives.
  const data = useDeferredValue(response)
  const updating = isPlaceholderData || data !== response
  const columns = useMemo(() => [
    {
      title: 'PR #',
      dataIndex: 'pr_number',
      key: 'pr_number',
      width: 96,
      render: (prNumber: number) => (
        <Link to={`/pr-pipeline/${prNumber}`} state={{ prOrigin: 'list' }} onClick={event => event.stopPropagation()} style={{ fontWeight: 500 }}>
          #{prNumber}
        </Link>
      ),
    },
    {
      title: '标题',
      dataIndex: 'title',
      key: 'title',
      width: 250,
      ellipsis: true,
    },
    {
      title: '目标分支',
      dataIndex: 'base_branch',
      key: 'base_branch',
      width: 128,
      ellipsis: true,
      render: (branch: string | null) => branch || '—',
    },
    {
      title: '作者',
      dataIndex: 'author',
      key: 'author',
      width: 150,
      render: (author: string, record: PullRequestResponse) => renderAvatar(author, record.author_avatar_url),
    },
    {
      title: '状态',
      dataIndex: 'state',
      key: 'state',
      width: 80,
      render: (state: string) => renderStateTag(state),
    },
    {
      title: '流水线阶段',
      dataIndex: 'pipeline_stage',
      key: 'pipeline_stage',
      width: 120,
      render: (stage: string | null) => renderPipelineStageTag(stage),
    },
    {
      title: 'Review 状态',
      dataIndex: 'review_status',
      key: 'review_status',
      width: 120,
      render: (status: string | null) => renderReviewStatusTag(status),
    },
    {
      title: 'CI 状态/耗时',
      dataIndex: 'ci_status',
      key: 'ci_status',
      width: 130,
      render: (status: string | null, record: PullRequestResponse) => {
        const tag = renderCIStatusTag(status)
        if (!record.ci_started_at && !record.ci_completed_at) {
          return tag
        }
        const tooltipLines: string[] = []
        if (record.ci_started_at) {
          tooltipLines.push(`开始 ${formatTimezone(record.ci_started_at)}`)
        }
        if (record.ci_completed_at) {
          tooltipLines.push(`结束 ${formatTimezone(record.ci_completed_at)}`)
        }
        return (
          <div style={{ cursor: 'help' }} title={tooltipLines.join('\n')}>
            {tag}
            {record.ci_duration_hours != null && (
              <div style={{ fontSize: 11, color: 'var(--text-tertiary)' }}>{formatHours(record.ci_duration_hours)}</div>
            )}
          </div>
        )
      },
    },
    {
      title: 'NPU 需求',
      dataIndex: 'npu_demand',
      key: 'npu_demand',
      width: 100,
      render: (demand: number, record: PullRequestResponse) => (
        <Tag
          color={demand > 0 ? 'orange' : 'default'}
          style={{ cursor: 'help' }}
          title={[
            `待执行/执行中 NPU 任务：${record.pending_npu_jobs || 0} 个`,
            `计划资源：${record.planned_npu || 0} 卡`,
            `当前已分配：${record.allocated_npu || 0} 卡`,
            `仍需资源：${demand || 0} 卡`,
          ].join('\n')}
        >
          {demand || 0} 卡
        </Tag>
      ),
    },
    {
      title: '草稿',
      dataIndex: 'is_draft',
      key: 'is_draft',
      width: 60,
      render: (draft: boolean | null) => draft ? <Badge status="warning" text="草稿" /> : <Badge status="default" text={draft === null ? '未知' : '—'} />,
    },
    {
      title: '首次 Review',
      dataIndex: 'time_to_first_review_hours',
      key: 'time_to_first_review_hours',
      width: 100,
      align: 'right' as const,
      className: 'pr-num',
      render: (hours: number | null) => formatHours(hours),
    },
    {
      title: '合并耗时',
      dataIndex: 'time_to_merge_hours',
      key: 'time_to_merge_hours',
      width: 100,
      align: 'right' as const,
      className: 'pr-num',
      render: (hours: number | null) => formatHours(hours),
    },
    {
      title: '创建时间',
      dataIndex: 'created_at',
      key: 'created_at',
      width: 140,
      className: 'pr-num',
      render: (date: string) => formatTimezone(date, 'YYYY-MM-DD HH:mm'),
    },
    {
      title: '更新时间',
      dataIndex: 'updated_at',
      key: 'updated_at',
      width: 140,
      className: 'pr-num',
      render: (date: string | null) => date ? formatTimezone(date, 'YYYY-MM-DD HH:mm') : '—',
    },
  ], [])

  const table = useMemo(() => {
    const items = data?.items || []
    return (
      <Table
        columns={columns}
        dataSource={items}
        rowKey="id"
        pagination={{
          current: page,
          pageSize,
          total: data?.total || 0,
          showSizeChanger: true,
          showTotal: (total) => `共 ${total} 个 PR`,
          onChange: onPageChange,
        }}
        scroll={items.length > 0 ? { x: 1528 } : undefined}
        onRow={(record: PullRequestResponse) => ({
          onClick: () => navigate(`/pr-pipeline/${record.pr_number}`, { state: { prOrigin: 'list' } }),
          style: { cursor: 'pointer' },
        })}
      />
    )
  }, [columns, data, navigate, onPageChange, page, pageSize])

  if (isLoadingError) return <ReadFailure />
  return (
    <Spin spinning={isLoading || updating}>
      <div className="ws-table-scroll" tabIndex={0} aria-busy={isLoading || updating} inert={updating}>{table}</div>
    </Spin>
  )
})

const ListTab = memo(function ListTab({ filters, onFiltersChange, page, pageSize, onPageChange }: ListTabProps) {
  const branchQuery = hooks.usePRPipelineBranches(true)
  const {
    state: stateFilter,
    author: authorFilter,
    pipeline_stage: stageFilter,
    is_draft: isDraftFilter,
    search: searchFilter,
  } = filters
  const [authorInput, setAuthorInput] = useState(authorFilter ?? '')
  const [searchInput, setSearchInput] = useState(searchFilter ?? '')
  const filtersRef = useRef(filters)
  filtersRef.current = filters

  useEffect(() => {
    setAuthorInput((prev) => (prev.trim() === (authorFilter ?? '') ? prev : (authorFilter ?? '')))
  }, [authorFilter])

  useEffect(() => {
    setSearchInput((prev) => (prev.trim() === (searchFilter ?? '') ? prev : (searchFilter ?? '')))
  }, [searchFilter])

  useEffect(() => {
    const normalized = authorInput.trim() || undefined
    if (normalized === filtersRef.current.author) return undefined
    const timer = window.setTimeout(() => {
      onFiltersChange({ ...filtersRef.current, author: normalized })
    }, 300)
    return () => window.clearTimeout(timer)
  }, [authorInput, onFiltersChange])

  useEffect(() => {
    const normalized = searchInput.trim() || undefined
    if (normalized === filtersRef.current.search) return undefined
    const timer = window.setTimeout(() => {
      onFiltersChange({ ...filtersRef.current, search: normalized })
    }, 300)
    return () => window.clearTimeout(timer)
  }, [searchInput, onFiltersChange])

  const updateFilter = (patch: Partial<DrillDownFilters>) => {
    onFiltersChange({ ...filters, ...patch })
  }
  const branches = filters.scope?.base_branch
  const branchScope: PRScope | undefined = branches?.length
    ? { all_time: true, base_branch: branches }
    : undefined
  const dateLabel = filters.date_basis === 'merged' ? '合入' : filters.date_basis === 'closed' ? '关闭' : '创建'
  // Defer the table, not the controlled inputs. Keep page and filters in one snapshot.
  const query = useMemo(() => ({ filters, page, pageSize }), [filters, page, pageSize])
  const results = useDeferredValue(query)
  const hasActiveFilters = Boolean(authorInput.trim() || searchInput.trim())
    || Object.values(filters).some(value => value != null && value !== '')

  return (
    <div className="ws-stack pr-list-view">
      <div className="ws-command-bar ws-command-bar--subtle pr-toolbar">
        <div className="ws-command-bar__start">
          <Select
            placeholder="状态"
            allowClear
            style={{ width: 120 }}
            value={stateFilter}
            onChange={(v) => updateFilter({ state: v, date_basis: undefined })}
            options={[
              { value: 'open', label: '开启' },
              { value: 'merged', label: '已合并' },
              { value: 'closed', label: '已关闭' },
            ]}
          />
          <Input
            placeholder="作者"
            allowClear
            style={{ width: 150 }}
            value={authorInput}
            onChange={(e) => setAuthorInput(e.target.value)}
          />
          {branchQuery.data && (
            <PRBranchSelect
              branches={branchQuery.data.branches}
              value={branches ?? []}
              onChange={values => {
                const scoped = filters.scope ?? { all_time: true as const }
                const scope = scoped.all_time && !values.length ? undefined : {
                  ...scoped, base_branch: values.length ? values : undefined,
                }
                updateFilter({ scope })
              }}
            />
          )}
          <Select
            placeholder="流水线阶段"
            allowClear
            style={{ width: 180 }}
            value={stageFilter}
            onChange={(v) => updateFilter({ pipeline_stage: v })}
            options={STAGE_COLUMNS.map((s) => ({ value: s, label: STAGE_LABELS[s] }))}
          />
          <Select
            aria-label="草稿"
            placeholder="草稿"
            allowClear
            style={{ width: 110 }}
            value={isDraftFilter === undefined ? undefined : isDraftFilter ? 'true' : 'false'}
            onChange={(v) => updateFilter({ is_draft: v === undefined ? undefined : v === 'true' })}
            options={[
              { value: 'true', label: '仅草稿' },
              { value: 'false', label: '非草稿' },
            ]}
          />
          <Input.Search
            placeholder="PR 编号或标题"
            allowClear
            style={{ width: 200 }}
            value={searchInput}
            onChange={(e) => setSearchInput(e.target.value)}
            onSearch={(v) => {
              setSearchInput(v)
              const normalized = v.trim() || undefined
              if (normalized !== filters.search) {
                updateFilter({ search: normalized })
              }
            }}
          />
        </div>
        <div className="ws-command-bar__end">
          {filters.scope?.start_date && (
            <Tag closable onClose={() => updateFilter({ scope: branchScope, date_basis: undefined })}>
              {dateLabel}于 {filters.scope.start_date} 至 {filters.scope.end_date}
            </Tag>
          )}
          {!branchQuery.data && branches?.length ? (
            <Tag closable onClose={() => updateFilter({ scope: undefined, date_basis: undefined })}>{branches.join('、')}</Tag>
          ) : null}
          {filters.ci_status && (
            <Tag closable onClose={() => updateFilter({ ci_status: undefined })}>
              CI {CI_STATUS_LABELS[filters.ci_status] || filters.ci_status}
            </Tag>
          )}
          {hasActiveFilters && (
            <button
              type="button"
              className="pr-clear-filters"
              onClick={() => {
                setAuthorInput('')
                setSearchInput('')
                onFiltersChange({})
              }}
            >
              清除筛选
            </button>
          )}
          <PRRefreshButton view="list" />
        </div>
      </div>

      <section className="ws-section-card ws-section-card--flush pr-list-card" aria-busy={query !== results} inert={query !== results}>
        <div className="ws-section-body">
          <ListResults {...results} onPageChange={onPageChange} />
        </div>
      </section>
    </div>
  )
})

const DURATION_ROWS = [
  { title: '首次评审', definition: 'first_response', key: 'first_response_hours' },
  { title: '评审至批准', definition: 'review_to_approval', key: 'review_to_approval_hours' },
  { title: 'CI 运行', definition: 'ci_duration', key: 'ci_duration_hours' },
  { title: '创建至合入', definition: 'total_cycle', key: 'total_cycle_hours' },
] as const

const MetricsTab = memo(function MetricsTab({ scope, onDrillDown }: DrillDownProps & { scope: PRScope }) {
  const { data, isLoading } = hooks.usePRPipelineMetrics(scope)
  const palette = useChartPalette()
  const tooltipStyle = useMemo(() => chartTooltipStyle(palette), [palette])
  const survivalChartData = useMemo(
    () => (data?.survival_distribution || []).map(point => ({ day: point.day, percent: point.cumulative_percent })),
    [data?.survival_distribution],
  )
  const slowest = data?.slowest_prs ?? []

  if (isLoading) return <LoadingState />
  if (!data) return <ReadFailure />

  const maxHours = Math.max(0.1, ...DURATION_ROWS.map(({ key }) => data[key]?.p90 ?? 0))
  const survivalCard = survivalChartData.length > 0 ? (
    <Card variant="borderless" title="已合并样本的累计耗时分布" className="pr-metrics-chart-card">
      <div className="ws-chart-stage">
        <ResponsiveContainer width="100%" height={280}>
          <AreaChart data={survivalChartData} margin={{ top: 8, right: 16, left: 0, bottom: 0 }}>
            <defs>
              <linearGradient id="survivalGrad" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor={palette.brand} stopOpacity={0.38} />
                <stop offset="100%" stopColor={palette.brand} stopOpacity={0.03} />
              </linearGradient>
            </defs>
            <CartesianGrid strokeDasharray="3 3" stroke={palette.grid} vertical={false} />
            <XAxis dataKey="day" tickFormatter={(d) => `${d}d`} tick={{ fontSize: 12, fill: palette.textTertiary }} axisLine={{ stroke: palette.axis }} tickLine={false} />
            <YAxis width={44} domain={[0, 100]} tickFormatter={(v) => `${v}%`} tick={{ fontSize: 12, fill: palette.textTertiary }} axisLine={false} tickLine={false} />
            <RechartsTooltip formatter={(v) => `${Math.round(Number(v))}%`} labelFormatter={(d) => `${d} 天内`} contentStyle={tooltipStyle} />
            <Area type="monotone" dataKey="percent" stroke={palette.brand} strokeWidth={2} fill="url(#survivalGrad)" name="已合并样本累计占比" isAnimationActive={false} />
          </AreaChart>
        </ResponsiveContainer>
      </div>
    </Card>
  ) : null

  const slowestCard = slowest.length > 0 ? (
    <Card variant="borderless" title="合入耗时最长的 PR" className="pr-metrics-chart-card pr-slowest">
      <ol>
        {slowest.map(pr => (
          <li key={pr.pr_number}>
            <Link to={`/pr-pipeline/${pr.pr_number}`} state={{ prOrigin: 'metrics' }} title={pr.title}>
              <span>#{pr.pr_number}</span>
              <span className="pr-slowest-title">{pr.title}</span>
              <strong>{formatHours(pr.hours)}</strong>
              <ArrowRightOutlined aria-hidden />
            </Link>
          </li>
        ))}
      </ol>
    </Card>
  ) : null

  return (
    <div className="ws-stack">
      <div className="ws-kpi-band ws-kpi-band--cols-3 pr-duration-kpis" role="region" aria-label="核心效能指标">
        <button
          type="button"
          className="ws-kpi-item ws-kpi-item--interactive ws-kpi-item--brand"
          onClick={() => onDrillDown({ state: 'merged' })}
        >
          <span className="ws-kpi-label">
            <span className="ws-kpi-dot" aria-hidden="true" />
            <MetricTitle title="已合并样本" definitionKey="analyzed_pr_count" />
          </span>
          <span className="ws-kpi-value">{data.total_cycle_hours?.count?.toLocaleString() ?? '—'}</span>
          <span className="ws-kpi-meta">按 PR 创建时间统计</span>
        </button>
        <div className="ws-kpi-item ws-kpi-item--success">
          <span className="ws-kpi-label">合入耗时中位数</span>
          <span className="ws-kpi-value">{formatHours(data.total_cycle_hours?.p50)}</span>
          <span className="ws-kpi-meta">{data.total_cycle_hours?.count ? '50% 的 PR 在此时长内合入' : '暂无合并样本'}</span>
        </div>
        <div className="ws-kpi-item ws-kpi-item--warning">
          <span className="ws-kpi-label">合入耗时 P90</span>
          <span className="ws-kpi-value">{formatHours(data.total_cycle_hours?.p90)}</span>
          <span className="ws-kpi-meta">{data.total_cycle_hours?.count ? '90% 的 PR 在此时长内合入' : '暂无合并样本'}</span>
        </div>
      </div>

      <section className="ws-section-card" aria-label="各阶段耗时分布">
        <div className="ws-section-header">
          <h4 className="ws-section-title">各阶段耗时分布</h4>
        </div>
        <div className="ws-table-scroll">
          <table className="pr-percentile-whiskers">
            <thead>
              <tr>
                <th scope="col">阶段</th>
                <th scope="col" className="pr-distribution">耗时对比<span>圆点为 P50，线段终点为 P90</span></th>
                <th scope="col">P50</th>
                <th scope="col">P90</th>
                <th scope="col">均值</th>
                <th scope="col">样本数</th>
              </tr>
            </thead>
            <tbody>
              {DURATION_ROWS.map(({ key, title, definition }) => {
                const metric = data[key]
                const p50 = metric?.p50
                const p90 = metric?.p90
                return (
                  <tr key={key}>
                    <th scope="row"><MetricTitle title={title} definitionKey={definition} /></th>
                    <td className="pr-distribution">
                      {p50 != null && p90 != null ? (
                        <div className="pr-duration-track" aria-hidden="true">
                          <span style={{ width: `${p90 / maxHours * 100}%` }} />
                          <i style={{ left: `${p50 / maxHours * 100}%` }} />
                        </div>
                      ) : <Text type="secondary">暂无样本</Text>}
                    </td>
                    <td>{formatHours(p50)}</td>
                    <td>{formatHours(p90)}</td>
                    <td>{formatHours(metric?.avg)}</td>
                    <td>{metric?.count?.toLocaleString() ?? '—'}</td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      </section>

      {survivalCard && slowestCard ? (
        <div className="ws-bento-2col">
          {survivalCard}
          {slowestCard}
        </div>
      ) : (
        <>
          {survivalCard}
          {slowestCard}
        </>
      )}
    </div>
  )
})

const REVIEWER_COLUMNS = [
  {
    title: '评审人',
    key: 'username',
    render: (_: unknown, record: PRPipelineContributor) => renderAvatar(record.username, record.avatar_url, record.avatar_base64),
  },
  {
    title: <MetricTitle title="评审次数" definitionKey="review_count" />,
    dataIndex: 'review_count',
    key: 'review_count',
    width: 110,
    align: 'right' as const,
    className: 'pr-num',
  },
  {
    title: <MetricTitle title="平均首评耗时" definitionKey="reviewer_first" />,
    dataIndex: 'avg_first_response_hours',
    key: 'avg_first_response_hours',
    width: 140,
    align: 'right' as const,
    className: 'pr-num',
    render: (value: number | null) => formatHours(value),
  },
]

const ContributorsTab = memo(function ContributorsTab({ scope, onDrillDown }: DrillDownProps & { scope: PRScope }) {
  const [authorSort, setAuthorSort] = useState('pr_count')
  const [reviewerSort, setReviewerSort] = useState('review_count')
  const [authorPage, setAuthorPage] = useState(1)
  const [reviewerPage, setReviewerPage] = useState(1)
  const pageSize = 20

  const { data: authorResponse, isLoading: authorLoading, isPlaceholderData: previousAuthors, isLoadingError: authorError } = hooks.usePRPipelineContributors(
    scope, 'author', (authorPage - 1) * pageSize, pageSize, undefined, authorSort,
  )
  const { data: reviewerResponse, isLoading: reviewerLoading, isPlaceholderData: previousReviewers, isLoadingError: reviewerError } = hooks.usePRPipelineContributors(
    scope, 'reviewer', (reviewerPage - 1) * pageSize, pageSize, undefined, reviewerSort,
  )

  const authorData = useDeferredValue(authorResponse)
  const reviewerData = useDeferredValue(reviewerResponse)
  const authors = authorData?.items || []
  const authorTotal = authorData?.total || 0
  const reviewers = reviewerData?.items || []
  const reviewerTotal = reviewerData?.total || 0

  const authorColumns = useMemo(
    () => [
      {
        title: '作者',
        key: 'username',
        render: (_: unknown, record: PRPipelineContributor) => renderAvatar(record.username, record.avatar_url, record.avatar_base64),
      },
      {
        title: <MetricTitle title="已提交" definitionKey="pr_count" />,
        dataIndex: 'pr_count',
        key: 'pr_count',
        width: 100,
        align: 'right' as const,
        className: 'pr-num',
        render: (val: number, record: PRPipelineContributor) => (
          <button className="pr-inline-link" type="button" onClick={() => onDrillDown({ author: record.username })}>{val}</button>
        ),
      },
      {
        title: <MetricTitle title="已合入" definitionKey="merged_count_contrib" />,
        dataIndex: 'merged_count',
        key: 'merged_count',
        width: 100,
        align: 'right' as const,
        className: 'pr-num',
        render: (val: number, record: PRPipelineContributor) => (
          <button className="pr-inline-link" type="button" onClick={() => onDrillDown({ author: record.username, state: 'merged' })}>{val}</button>
        ),
      },
      {
        title: <MetricTitle title="仍开启" definitionKey="open_count_contrib" />,
        dataIndex: 'open_count',
        key: 'open_count',
        width: 100,
        align: 'right' as const,
        className: 'pr-num',
        render: (val: number | undefined, record: PRPipelineContributor) => val == null ? '—' : (
          <button className="pr-inline-link" type="button" onClick={() => onDrillDown({ author: record.username, state: 'open' })}>{val}</button>
        ),
      },
    ],
    [onDrillDown],
  )

  return (
    <div className="ws-bento-7-5 ws-bento-align-start pr-contributors-grid">
      <Card
        variant="borderless"
        title="作者交付"
        extra={
          <Select
            aria-label="作者排序"
            size="small"
            style={{ width: 132 }}
            value={authorSort}
            onChange={(val) => { setAuthorSort(val); setAuthorPage(1) }}
            options={[
              { label: '提交数降序', value: 'pr_count' },
              { label: '合入数降序', value: 'merged_count' },
              { label: '开启数降序', value: 'open_count' },
            ]}
          />
        }
      >
        <div className="ws-table-scroll" tabIndex={0}>
          <Table
            columns={authorColumns}
            dataSource={authors}
            loading={authorLoading || previousAuthors || authorData !== authorResponse}
            locale={authorError ? { emptyText: <ReadFailure /> } : undefined}
            tableLayout="fixed"
            scroll={authors.length > 0 ? { x: 440 } : undefined}
            rowKey="username"
            pagination={{
              current: authorPage,
              pageSize,
              total: authorTotal,
              onChange: (p) => setAuthorPage(p),
              showSizeChanger: false,
            }}
          />
        </div>
      </Card>

      <Card
        variant="borderless"
        title="评审参与"
        extra={
          <Select
            aria-label="评审人排序"
            size="small"
            style={{ width: 144 }}
            value={reviewerSort}
            onChange={(val) => { setReviewerSort(val); setReviewerPage(1) }}
            options={[
              { label: '评审次数降序', value: 'review_count' },
              { label: '首评耗时升序', value: 'avg_first_response_hours' },
            ]}
          />
        }
      >
        <div className="ws-table-scroll" tabIndex={0}>
          <Table
            columns={REVIEWER_COLUMNS}
            dataSource={reviewers}
            loading={reviewerLoading || previousReviewers || reviewerData !== reviewerResponse}
            locale={reviewerError ? { emptyText: <ReadFailure /> } : undefined}
            tableLayout="fixed"
            scroll={reviewers.length > 0 ? { x: 380 } : undefined}
            rowKey="username"
            pagination={{
              current: reviewerPage,
              pageSize,
              total: reviewerTotal,
              onChange: (p) => setReviewerPage(p),
              showSizeChanger: false,
            }}
          />
        </div>
      </Card>
    </div>
  )
})

type PRPipelineBoardProps =
  | { view: PRPipelineView; children?: never }
  | { view?: never; children: ReactNode }

const PRPipelineBoard = ({ view, children }: PRPipelineBoardProps) => {
  const navigate = useNavigate()
  const location = useLocation()
  const [filters, setFilters] = useState<PRFilters>({ preset: 'all', branches: [] })
  const [today, setToday] = useState(prToday)
  const isReport = view?.id === 'overview' || view?.id === 'metrics'
  const needsBranches = isReport || view?.id === 'kanban'
  const branchQuery = hooks.usePRPipelineBranches(needsBranches)
  const collaboration = view?.id === 'metrics' && new URLSearchParams(location.search).get('tab') === 'collaboration'
  const { scope, range } = useMemo(() => resolvePRFilters(filters, today), [filters, today])
  const [listFilters, setListFilters] = useState<DrillDownFilters>({})
  const [listPage, setListPage] = useState(1)
  const [listPageSize, setListPageSize] = useState(20)
  const [listFromReport, setListFromReport] = useState(false)
  const freshList = view?.id === 'list' && listFromReport && !location.state?.fromPRReport
  if (freshList) {
    setListFromReport(false)
    setListFilters({})
    setListPage(1)
  }

  const syncDay = useCallback(() => {
    const next = prToday()
    if (next === today) return false
    setToday(next)
    return true
  }, [today])
  useEffect(() => {
    if (!isReport) return
    syncDay()
    return subscribeDayRollover(syncDay)
  }, [isReport, syncDay])

  const handleFiltersChange = useCallback((filters: DrillDownFilters) => {
    setListFilters(filters)
    setListPage(1)
  }, [])
  const handlePageChange = useCallback((page: number, size: number) => {
    setListPage(page)
    setListPageSize(size)
  }, [])
  const handleDrillDown = useCallback((criteria: DrillDownFilters) => {
    // Only an explicit report drill-down carries its range and branch to the list.
    const selected = criteria.scope ?? (isReport ? scope : undefined)
    const scoped = selected && (!selected.all_time || selected.base_branch?.length) ? selected : undefined
    setListFromReport(true)
    handleFiltersChange({ ...criteria, scope: scoped, date_basis: criteria.date_basis === 'created' ? undefined : criteria.date_basis })
    navigate('/pr-pipeline/list', { state: { fromPRReport: true } })
  }, [handleFiltersChange, isReport, navigate, scope])

  // Keep only the navigation state when a detail page replaces the board.
  if (!view) return children

  const viewportClass = view.id === 'list'
    ? ' pr-board--viewport pr-board--list'
    : view.id === 'kanban'
      ? ' pr-board--viewport pr-board--kanban'
      : collaboration
        ? ' pr-board--viewport pr-board--contributors'
        : ''

  return (
    <div className={`pr-board ws-container-scope ws-stack${viewportClass}`}>
      <h1 className="pr-view-title">{view.name}</h1>
      {isReport && (
        <PRPipelineActions
          key={view.id}
          view={view}
          filters={filters}
          range={range}
          branches={branchQuery.data?.branches ?? []}
          loading={branchQuery.isLoading}
          collaboration={collaboration}
          onCollaborationChange={show => navigate(show ? '/pr-pipeline/metrics?tab=collaboration' : '/pr-pipeline/metrics', { replace: true })}
          onChange={setFilters}
          syncDay={syncDay}
        />
      )}
      {needsBranches && branchQuery.isLoading && <LoadingState />}
      {needsBranches && branchQuery.isLoadingError && (
        <Alert type="error" showIcon message="分支读取失败" action={<Button onClick={() => void branchQuery.refetch()}>重试</Button>} />
      )}
      {view.id === 'overview' && branchQuery.data && (
        <DeliveryOverview scope={scope} onDrillDown={handleDrillDown} />
      )}
      {view.id === 'kanban' && branchQuery.data && (
        <WorkBoard
          scope={scope}
          branches={branchQuery.data.branches}
          onBranchesChange={branches => setFilters(current => ({ ...current, branches }))}
        />
      )}
      {view.id === 'list' && (
        <ListTab
          filters={listFilters}
          onFiltersChange={handleFiltersChange}
          page={listPage}
          pageSize={listPageSize}
          onPageChange={handlePageChange}
        />
      )}
      {view.id === 'metrics' && branchQuery.data && (
        collaboration
          ? <ContributorsTab key={JSON.stringify(scope)} scope={scope} onDrillDown={handleDrillDown} />
          : <MetricsTab scope={scope} onDrillDown={handleDrillDown} />
      )}
    </div>
  )
}

export default PRPipelineBoard
