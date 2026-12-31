import {
  ArrowRightOutlined,
  BranchesOutlined,
  CloseCircleOutlined,
  ExclamationCircleOutlined,
  InfoCircleOutlined,
  PlusCircleOutlined,
  PullRequestOutlined,
  SearchOutlined,
} from '@ant-design/icons'
import {
  Alert,
  Button,
  Checkbox,
  ConfigProvider,
  Empty,
  Input,
  Pagination,
  Select,
  Table,
  Tag,
  Tooltip,
  type TableColumnsType,
} from 'antd'
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { LoadingState } from '../components/LoadingFeedback'
import { PRBranchSelect, PRRefreshButton } from '../components/PRPipelineActions'
import { usePermissions } from '../hooks/usePermissions'
import { usePRActivity, usePRWorkQueue } from '../hooks/usePRPipeline'
import type {
  PRListParams,
  PRScope,
  PRWorkItem,
  PRWorkQueue,
  PRWorkQueueParams,
  PRWorkReason,
  PRWorkSort,
} from '../services/prPipeline'
import { formatTimezone, fromTimezoneNow } from '../utils/timezone'
import './PRWorkQueue.css'

const reasons = {
  first_review: { label: '待首次评审', color: 'orange', tone: 'warning', hint: '尚未记录首次评审' },
  changes: { label: '待作者修改', color: 'orange', tone: 'warning', hint: '有评审人要求修改' },
  ci_failed: { label: 'CI 失败', color: 'red', tone: 'danger', hint: '最近记录的 CI 失败或需要干预' },
  reviewing: { label: '评审中', color: 'blue', tone: 'brand', hint: '已有评审记录，尚未记录批准或修改请求' },
  ci_running: { label: 'CI 进行中', color: 'processing', tone: 'brand', hint: 'CI 排队或执行中' },
  conflict: { label: '合并冲突', color: 'error', tone: 'danger', hint: '存在代码合并冲突，需先解决冲突后才能合入' },
  verify: { label: '待确认合入', color: 'green', tone: 'success', hint: '已记录批准和 CI 通过，仍需确认合入条件' },
  ci_unknown: { label: 'CI 待核实', color: 'default', tone: 'neutral', hint: 'CI 已取消、缺少记录或结论不明确' },
} as const satisfies Record<PRWorkReason, { label: string; color: string; tone: string; hint: string }>

const reasonKeys = Object.keys(reasons) as PRWorkReason[]
const reasonGroups: ReadonlyArray<{ label: string; keys: readonly PRWorkReason[] }> = [
  { label: '评审', keys: ['first_review', 'reviewing', 'changes'] },
  { label: 'CI', keys: ['ci_failed', 'ci_running', 'ci_unknown'] },
  { label: '合入', keys: ['conflict', 'verify'] },
]

const DEFAULT_SORT: PRWorkSort = 'updated_desc'
const SORT_OPTIONS: Array<{ value: PRWorkSort; label: string }> = [
  { value: 'updated_desc', label: '最近活跃' },
  { value: 'created_desc', label: '最新创建' },
  { value: 'created_asc', label: '滞留最久' },
]
const VALID_SORTS = new Set<PRWorkSort>(['updated_desc', 'created_desc', 'created_asc'])

const ACTIVE_DAY_OPTIONS = [
  { value: 0, label: '全部活跃期' },
  { value: 7, label: '近 7 天活跃' },
  { value: 30, label: '近 30 天活跃' },
  { value: 90, label: '近 90 天活跃' },
]
const VALID_ACTIVE_DAYS = new Set<number>([7, 30, 90])

const DEDUP_HINT = '同一个 PR 可能同时命中多个原因，因此各原因计数之和可能大于「全部非草稿」；「全部非草稿」按 PR 去重统计'
const queuePath = '/pr-pipeline/kanban'
const defaultPageSize = 20
const pageSizeOptions = ['10', '20', '50', '100']
const workBoardControlTheme = { token: { controlHeight: 32, fontSize: 13 } }

type WorkQueueUrlState = {
  reason?: PRWorkReason
  sort: PRWorkSort
  days?: number
  noConflict: boolean
  q?: string
  page: number
}

type WorkQueueQueryPatch = Partial<WorkQueueUrlState>

function parseWorkQueueUrl(params: URLSearchParams): WorkQueueUrlState {
  const reason = reasonKeys.find(key => key === params.get('reason'))
  const rawSort = params.get('sort') as PRWorkSort | null
  const sort: PRWorkSort = rawSort && VALID_SORTS.has(rawSort) ? rawSort : DEFAULT_SORT
  const rawDays = Number(params.get('days'))
  const days = Number.isSafeInteger(rawDays) && VALID_ACTIVE_DAYS.has(rawDays) ? rawDays : undefined
  const rawNoConflict = params.get('no_conflict')
  const noConflict = rawNoConflict === '1' || rawNoConflict === 'true'
  const q = params.get('q')?.trim() || undefined
  const requestedPage = Number(params.get('page'))
  const page = Number.isSafeInteger(requestedPage) && requestedPage > 0 ? requestedPage : 1
  return { reason, sort, days, noConflict, q, page }
}

function buildWorkQueueUrl(state: WorkQueueUrlState): URLSearchParams {
  const next = new URLSearchParams()
  if (state.reason) next.set('reason', state.reason)
  if (state.sort && state.sort !== DEFAULT_SORT) next.set('sort', state.sort)
  if (state.days && VALID_ACTIVE_DAYS.has(state.days)) next.set('days', String(state.days))
  if (state.noConflict) next.set('no_conflict', '1')
  if (state.q?.trim()) next.set('q', state.q.trim())
  if (state.page > 1) next.set('page', String(state.page))
  return next
}

function getDisplayReasons(item: Pick<PRWorkItem, 'reasons' | 'has_conflict'>): PRWorkReason[] {
  const list = item.reasons.filter((key): key is PRWorkReason => key in reasons)
  if (item.has_conflict && !list.includes('conflict')) {
    return [...list, 'conflict']
  }
  return list
}

function formatItemTimeTooltip(item: Pick<PRWorkItem, 'created_at' | 'updated_at'>): string {
  const created = `创建于 ${formatTimezone(item.created_at)}`
  if (!item.updated_at) return created
  return `更新于 ${formatTimezone(item.updated_at)} · ${created}`
}

function ActivitySummary({ scope, queue, onDrillDown }: {
  scope: PRScope
  queue: PRWorkQueue
  onDrillDown: (criteria: Pick<PRListParams, 'state' | 'scope' | 'date_basis'>) => void
}) {
  const full = usePermissions()('pr.read')
  const { data, isLoading, isLoadingError } = usePRActivity(scope)
  const cards = [
    {
      title: '当前开启', count: queue.open_count, caption: `含草稿 ${queue.draft_count.toLocaleString()} 个`,
      icon: PullRequestOutlined, tone: 'brand',
      filters: { state: 'open', scope: { all_time: true, base_branch: scope.base_branch } },
    },
    {
      title: scope.all_time ? '累计创建' : '期间新增', count: data?.created, caption: '按创建时间',
      icon: PlusCircleOutlined, tone: 'brand', filters: { date_basis: 'created' },
    },
    {
      title: scope.all_time ? '累计合入' : '期间合入', count: data?.merged, caption: '按合入时间',
      icon: BranchesOutlined, tone: 'success', filters: { state: 'merged', date_basis: 'merged' },
    },
    {
      title: '未合入关闭', count: data?.closed, caption: '按关闭时间',
      icon: CloseCircleOutlined, tone: 'neutral', filters: { state: 'closed', date_basis: 'closed' },
    },
  ] as const
  return (
    <>
      <div className="ws-kpi-band ws-kpi-band--cols-4 pr-volume-band" role="region" aria-label="PR 交付概览" aria-busy={isLoading}>
        {cards.map(({ title, count, caption, icon: Icon, tone, filters }) => (
          <button
            key={title}
            className={`ws-kpi-item ws-kpi-item--interactive ws-kpi-item--quiet pr-volume-item ws-kpi-item--${tone} pr-volume-item--${tone}`}
            type="button" disabled={!full || count == null} onClick={() => onDrillDown(filters)}
          >
            <span className="ws-kpi-label pr-volume-label">
              <span className="ws-kpi-dot" aria-hidden />{title}<Icon className="pr-volume-icon" aria-hidden />
            </span>
            <span className="ws-kpi-value">{count?.toLocaleString() ?? '—'}</span>
            <span className="ws-kpi-meta pr-volume-meta">{caption}<ArrowRightOutlined rotate={-45} className="pr-drill-arrow" /></span>
          </button>
        ))}
      </div>
      {isLoadingError && <Alert type="error" showIcon message="交付数据读取失败，请刷新重试" />}
    </>
  )
}

function ReasonTags({ keys }: { keys: PRWorkReason[] }) {
  return (
    <>
      {keys.map(key => {
        const meta = reasons[key]
        return (
          <Tooltip key={key} title={meta.hint}>
            <Tag
              color={meta.color}
              icon={key === 'conflict' ? <ExclamationCircleOutlined /> : undefined}
              className={key === 'conflict' ? 'pr-work-tag--conflict' : undefined}
            >
              {meta.label}
            </Tag>
          </Tooltip>
        )
      })}
    </>
  )
}

function WorkRows({ items, compact = false }: { items: PRWorkQueue['items']; compact?: boolean }) {
  const full = usePermissions()('pr.read')
  if (!items.length) return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="当前没有符合条件的待办 PR" />
  return (
    <ul className={`pr-work-rows${compact ? ' is-compact' : ''}`}>
      {items.map(pr => {
        const displayReasons = getDisplayReasons(pr)
        const primaryTime = pr.updated_at
          ? `更新于 ${fromTimezoneNow(pr.updated_at)}`
          : `创建于 ${fromTimezoneNow(pr.created_at)}`
        return (
          <li key={pr.pr_number}>
            <Link
              to={full ? `/pr-pipeline/${pr.pr_number}` : `https://github.com/vllm-project/vllm-ascend/pull/${pr.pr_number}`}
              target={full ? undefined : '_blank'}
              rel={full ? undefined : 'noopener noreferrer'}
              state={{ prOrigin: compact ? 'overview' : 'kanban' }}
            >
              <span className="pr-work-subject">
                <strong title={pr.title}>{pr.title}</strong>
                <span className="pr-work-meta">
                  <span>#{pr.pr_number}</span>
                  {!compact && <span>{pr.author}</span>}
                  <span title={pr.base_branch ?? undefined}>{pr.base_branch || '—'}</span>
                  {compact && <ReasonTags keys={displayReasons} />}
                </span>
              </span>
              {!compact && <span className="pr-work-tags"><ReasonTags keys={displayReasons} /></span>}
              <span className="pr-work-time" title={formatItemTimeTooltip(pr)}>{primaryTime}</span>
              <ArrowRightOutlined />
            </Link>
          </li>
        )
      })}
    </ul>
  )
}

function ReasonChart({ queue, onFilter }: { queue: PRWorkQueue; onFilter?: (key: PRWorkReason) => void }) {
  const order = [...reasonKeys].sort((a, b) => (queue.counts[b] ?? 0) - (queue.counts[a] ?? 0))
  return (
    <section className="ws-section-card pr-work-card">
      <div className="ws-section-header">
        <h4 className="ws-section-title">
          待办原因
          <Tooltip title={DEDUP_HINT}>
            <InfoCircleOutlined />
          </Tooltip>
        </h4>
        <span className="pr-stage-total-pill">{queue.total.toLocaleString()} 个 PR</span>
      </div>
      {queue.total ? (
        <div className="pr-work-bars">
          {order.map(key => {
            const count = queue.counts[key] ?? 0
            const content = (
              <>
                <span>{reasons[key].label}</span>
                <span className="pr-work-track"><span style={{ width: `${count / queue.total * 100}%` }} /></span>
                <strong>{count.toLocaleString()}</strong>
              </>
            )
            const className = `pr-work-bar is-${reasons[key].tone}`
            return onFilter
              ? <button key={key} type="button" className={className} title={reasons[key].hint} onClick={() => onFilter(key)}>{content}</button>
              : <Link key={key} to={`${queuePath}?reason=${key}`} className={className} title={reasons[key].hint}>{content}</Link>
          })}
        </div>
      ) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无待办原因" />}
    </section>
  )
}

type CommonProps = { scope: PRScope; fallback: ReactNode }

export function DeliveryOverview({ scope, fallback, onDrillDown }: CommonProps & {
  onDrillDown: (criteria: Pick<PRListParams, 'state' | 'scope' | 'date_basis'>) => void
}) {
  const full = usePermissions()('pr.read')
  const [page, setPage] = useState(1)
  const [reason, setReason] = useState<PRWorkReason>()
  const branchKey = (scope.base_branch ?? []).join(',')

  useEffect(() => {
    setPage(1)
  }, [branchKey])

  const queryParams = useMemo<PRWorkQueueParams>(() => {
    const next: PRWorkQueueParams = {
      sort_by: DEFAULT_SORT,
      page,
      page_size: 4,
    }
    if (scope.base_branch?.length) next.base_branch = scope.base_branch
    if (reason) next.reason = reason
    return next
  }, [scope.base_branch, page, reason])

  const { data, isLoading, isPlaceholderData } = usePRWorkQueue(queryParams)
  if (data === null) return fallback
  if (isLoading) return <LoadingState />
  if (!data) return <Alert type="error" showIcon message="当前待办读取失败，请刷新重试" />
  return (
    <div className="pr-overview ws-stack">
      <ActivitySummary scope={scope} queue={data} onDrillDown={onDrillDown} />
      <div className="ws-bento-7-5 pr-work-grid">
        <section className="ws-section-card pr-work-card">
          <div className="ws-section-header">
            <h4 className="ws-section-title">
              当前待办
              <Tooltip title="默认按最近活跃排序，展示仍开启的非草稿 PR">
                <InfoCircleOutlined />
              </Tooltip>
            </h4>
            {full ? (
              <Link className="pr-inline-link" to={queuePath}>查看全部 <ArrowRightOutlined /></Link>
            ) : reason && (
              <Tag closable onClose={() => { setReason(undefined); setPage(1) }}>{reasons[reason].label}</Tag>
            )}
          </div>
          <div className={`pr-work-rows-wrap${isPlaceholderData ? ' ws-stale' : ''}`}>
            <WorkRows items={data.items} compact />
          </div>
          {!full && data.matched > 4 && (
            <Pagination
              current={page}
              pageSize={4}
              total={data.matched}
              showSizeChanger={false}
              onChange={setPage}
              className="pr-work-pagination"
            />
          )}
        </section>
        <ReasonChart queue={data} onFilter={full ? undefined : key => { setReason(key); setPage(1) }} />
      </div>
    </div>
  )
}

export function WorkBoard({ scope, branches, onBranchesChange, fallback }: CommonProps & {
  branches: string[]
  onBranchesChange: (branches: string[]) => void
}) {
  const full = usePermissions()('pr.read')
  const [params, setParams] = useSearchParams()
  const [pageSize, setPageSize] = useState(defaultPageSize)
  const tableWrapRef = useRef<HTMLDivElement>(null)

  const urlState = useMemo(() => parseWorkQueueUrl(params), [params])
  const { reason, sort, days: activeDays, noConflict: excludeConflicts, q: search, page } = urlState

  const [searchInput, setSearchInput] = useState(search ?? '')
  const searchRef = useRef(search)
  searchRef.current = search

  useEffect(() => {
    setSearchInput(prev => (prev.trim() === (search ?? '') ? prev : (search ?? '')))
  }, [search])

  const updateQuery = useCallback((patch: WorkQueueQueryPatch) => {
    setParams(prev => {
      const current = parseWorkQueueUrl(prev)
      const nextState: WorkQueueUrlState = {
        reason: 'reason' in patch ? patch.reason : current.reason,
        sort: 'sort' in patch ? (patch.sort ?? DEFAULT_SORT) : current.sort,
        days: 'days' in patch ? patch.days : current.days,
        noConflict: 'noConflict' in patch ? Boolean(patch.noConflict) : current.noConflict,
        q: 'q' in patch ? (patch.q?.trim() || undefined) : current.q,
        page: 'page' in patch ? (patch.page ?? 1) : 1,
      }
      return buildWorkQueueUrl(nextState)
    }, { replace: true })
  }, [setParams])

  useEffect(() => {
    const normalized = searchInput.trim() || undefined
    if (normalized === searchRef.current) return undefined
    const delay = normalized ? 300 : 0
    const timer = window.setTimeout(() => {
      updateQuery({ q: normalized })
    }, delay)
    return () => window.clearTimeout(timer)
  }, [searchInput, updateQuery])

  const selectedBranches = scope.base_branch ?? []
  const branchKey = selectedBranches.join(',')

  const queueParams = useMemo<PRWorkQueueParams>(() => {
    const next: PRWorkQueueParams = {
      sort_by: sort,
      page,
      page_size: pageSize,
    }
    if (scope.base_branch?.length) next.base_branch = scope.base_branch
    if (reason) next.reason = reason
    if (search) next.search = search
    if (activeDays != null) next.active_days = activeDays
    if (excludeConflicts) next.exclude_conflicts = true
    return next
  }, [scope.base_branch, reason, sort, search, activeDays, excludeConflicts, page, pageSize])

  const { data, isLoading, isFetching, isPlaceholderData } = usePRWorkQueue(queueParams)

  useEffect(() => {
    const scroller = tableWrapRef.current?.querySelector<HTMLElement>('.ant-table-content')
    scroller?.scrollTo({ top: 0 })
  }, [branchKey, reason, sort, activeDays, excludeConflicts, search, page, pageSize])

  const columns = useMemo<TableColumnsType<PRWorkItem>>(() => [
    {
      title: 'PR #',
      dataIndex: 'pr_number',
      key: 'pr_number',
      width: 96,
      render: (prNumber: number) => (
        <Link
          className="pr-work-pr-link"
          to={full ? `/pr-pipeline/${prNumber}` : `https://github.com/vllm-project/vllm-ascend/pull/${prNumber}`}
          target={full ? undefined : '_blank'}
          rel={full ? undefined : 'noopener noreferrer'}
          state={{ prOrigin: 'kanban' }}
        >
          #{prNumber}
        </Link>
      ),
    },
    {
      title: '标题',
      dataIndex: 'title',
      key: 'title',
      ellipsis: { showTitle: false },
      render: (title: string, record: PRWorkItem) => (
        <Tooltip title={title} placement="topLeft">
          <Link
            className="pr-work-title-link"
            to={full ? `/pr-pipeline/${record.pr_number}` : `https://github.com/vllm-project/vllm-ascend/pull/${record.pr_number}`}
            target={full ? undefined : '_blank'}
            rel={full ? undefined : 'noopener noreferrer'}
            state={{ prOrigin: 'kanban' }}
          >
            {title}
          </Link>
        </Tooltip>
      ),
    },
    {
      title: '作者',
      dataIndex: 'author',
      key: 'author',
      width: 144,
      ellipsis: true,
      render: (author: string | null) => <span className="pr-work-author" title={author ?? undefined}>{author || '—'}</span>,
    },
    {
      title: '分支',
      dataIndex: 'base_branch',
      key: 'base_branch',
      width: 140,
      ellipsis: true,
      render: (branch: string | null) => branch
        ? <Tag className="pr-work-branch-tag" title={branch}>{branch}</Tag>
        : <span className="pr-work-muted">—</span>,
    },
    {
      title: '待办原因',
      dataIndex: 'reasons',
      key: 'reasons',
      width: 256,
      render: (_: PRWorkReason[], record: PRWorkItem) => (
        <span className="pr-work-tags">
          <ReasonTags keys={getDisplayReasons(record)} />
        </span>
      ),
    },
    {
      title: '活跃时间',
      dataIndex: 'updated_at',
      key: 'updated_at',
      width: 148,
      render: (_: string | null | undefined, record: PRWorkItem) => {
        const updatedText = record.updated_at ? `更新于 ${fromTimezoneNow(record.updated_at)}` : null
        const createdText = `创建于 ${fromTimezoneNow(record.created_at)}`
        return (
          <Tooltip title={formatItemTimeTooltip(record)}>
            <div className="pr-work-time-cell">
              <span className="pr-work-time-primary">{updatedText ?? createdText}</span>
              {updatedText && <span className="pr-work-time-secondary">{createdText}</span>}
            </div>
          </Tooltip>
        )
      },
    },
  ], [full])

  if (data === null) return fallback
  const hasFilters = Boolean(
    reason
    || selectedBranches.length > 0
    || sort !== DEFAULT_SORT
    || activeDays != null
    || excludeConflicts
    || searchInput.trim(),
  )
  const items = data?.items ?? []

  return (
    <ConfigProvider theme={workBoardControlTheme}>
      <section
        className="ws-section-card ws-section-card--flush pr-work-card pr-work-board-card"
        aria-label="待办看板"
        aria-busy={isFetching}
      >
        <div className="ws-command-bar pr-work-command-bar">
          <div className="ws-command-bar__start pr-work-controls">
            <PRBranchSelect
              branches={branches}
              value={selectedBranches}
              onChange={values => {
                onBranchesChange(values)
                updateQuery({ page: 1 })
              }}
            />
            <Input
              className="pr-work-search"
              prefix={<SearchOutlined className="pr-work-search-icon" aria-hidden="true" />}
              allowClear
              aria-label={full ? '搜索 PR 编号、标题或作者' : '搜索 PR 编号或标题'}
              placeholder={full ? '搜索 PR 编号 / 标题 / 作者' : '搜索 PR 编号 / 标题'}
              value={searchInput}
              onChange={event => setSearchInput(event.target.value)}
              onPressEnter={() => {
                const normalized = searchInput.trim() || undefined
                if (normalized !== search) updateQuery({ q: normalized })
              }}
            />
            <Select<PRWorkSort>
              className="pr-work-sort"
              aria-label="排序方式"
              value={sort}
              options={SORT_OPTIONS}
              onChange={nextSort => updateQuery({ sort: nextSort })}
            />
            <Select<number>
              className="pr-work-active-days"
              aria-label="活跃时间窗口"
              value={activeDays ?? 0}
              options={ACTIVE_DAY_OPTIONS}
              onChange={value => updateQuery({ days: value > 0 ? value : undefined })}
            />
            <Checkbox
              className={`pr-work-conflict-toggle${excludeConflicts ? ' is-checked' : ''}`}
              checked={excludeConflicts}
              onChange={event => {
                const checked = event.target.checked
                updateQuery({
                  noConflict: checked,
                  ...(checked && reason === 'conflict' ? { reason: undefined } : {}),
                })
              }}
            >
              排除合并冲突
            </Checkbox>
          </div>
          <div className="ws-command-bar__end">
            {hasFilters && (
              <Button
                size="small"
                type="text"
                onClick={() => {
                  if (selectedBranches.length > 0) onBranchesChange([])
                  setSearchInput('')
                  setParams(new URLSearchParams(), { replace: true })
                }}
              >
                清空筛选
              </Button>
            )}
            <PRRefreshButton view="kanban" disabled={isLoading} />
          </div>
        </div>

        <div className="pr-work-filter-strip" role="group" aria-label="按待办原因筛选">
          <div className="pr-work-filter-all">
            <Tooltip title="全部当前筛选范围内开启的非草稿 PR（按 PR 去重计数）">
              <button
                type="button"
                className={`pr-work-pill${reason === undefined ? ' is-active' : ''}`}
                aria-pressed={reason === undefined}
                onClick={() => updateQuery({ reason: undefined })}
              >
                <span>全部非草稿</span>
                <span className="pr-work-pill__count">{data ? data.total.toLocaleString() : '—'}</span>
              </button>
            </Tooltip>
            <Tooltip title={DEDUP_HINT}>
              <button
                type="button"
                className="ws-toolbar-info-trigger pr-work-strip-info"
                aria-label="待办计数说明"
              >
                <InfoCircleOutlined />
              </button>
            </Tooltip>
          </div>

          {reasonGroups.map(group => (
            <div key={group.label} className="pr-work-filter-group">
              <span className="pr-work-filter-group__label">{group.label}</span>
              {group.keys.map(key => {
                const count = data ? (data.counts[key] ?? 0) : undefined
                const active = reason === key
                const isZero = count === 0 && !active
                return (
                  <Tooltip key={key} title={reasons[key].hint}>
                    <button
                      type="button"
                      className={`pr-work-pill${active ? ' is-active' : ''}${isZero ? ' is-zero' : ''}`}
                      aria-pressed={active}
                      onClick={() => {
                        if (active) {
                          updateQuery({ reason: undefined })
                        } else if (key === 'conflict' && excludeConflicts) {
                          updateQuery({ reason: key, noConflict: false })
                        } else {
                          updateQuery({ reason: key })
                        }
                      }}
                    >
                      <span className={`pr-work-pill__dot is-${reasons[key].tone}`} aria-hidden="true" />
                      <span>{reasons[key].label}</span>
                      <span className="pr-work-pill__count">{count != null ? count.toLocaleString() : '—'}</span>
                    </button>
                  </Tooltip>
                )
              })}
            </div>
          ))}
        </div>

        {isLoading ? (
          <div className="pr-work-loading">
            <LoadingState />
          </div>
        ) : data ? (
          <div
            ref={tableWrapRef}
            className={`ws-table-scroll pr-work-table-scroll${isPlaceholderData ? ' ws-stale' : ''}`}
            role="region"
            aria-label="待办 PR 列表"
            tabIndex={0}
          >
            <Table<PRWorkItem>
              size="middle"
              columns={columns}
              dataSource={items}
              rowKey="pr_number"
              tableLayout="fixed"
              scroll={items.length > 0 ? { x: 1020 } : undefined}
              locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="当前没有符合条件的待办 PR" /> }}
              pagination={{
                current: page,
                total: data.matched,
                pageSize,
                showSizeChanger: true,
                pageSizeOptions,
                showTotal: total => `共 ${total.toLocaleString()} 条`,
                onChange: (current, nextSize) => {
                  if (nextSize !== pageSize) {
                    setPageSize(nextSize)
                    updateQuery({ page: 1 })
                  } else {
                    updateQuery({ page: current })
                  }
                },
              }}
            />
          </div>
        ) : (
          <div className="pr-work-error">
            <Alert type="error" showIcon message="当前待办读取失败，请刷新重试" />
          </div>
        )}
      </section>
    </ConfigProvider>
  )
}
