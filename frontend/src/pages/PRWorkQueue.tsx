import { ArrowRightOutlined, BranchesOutlined, CloseCircleOutlined, InfoCircleOutlined, PlusCircleOutlined, PullRequestOutlined } from '@ant-design/icons'
import { Alert, Empty, Pagination, Tag, Tooltip } from 'antd'
import { usePermissions } from '../hooks/usePermissions'
import { useState, type ReactNode } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { LoadingState } from '../components/LoadingFeedback'
import { PRBranchSelect, PRRefreshButton } from '../components/PRPipelineActions'
import { usePRActivity, usePRWorkQueue } from '../hooks/usePRPipeline'
import type { PRListParams, PRScope, PRWorkQueue, PRWorkReason } from '../services/prPipeline'
import { formatTimezone, fromTimezoneNow } from '../utils/timezone'
import './PRWorkQueue.css'

const reasons = {
  first_review: { label: '待首次评审', color: 'orange', tone: 'warning', hint: '尚未记录首次评审' },
  changes: { label: '待作者修改', color: 'orange', tone: 'warning', hint: '有评审人要求修改' },
  ci_failed: { label: 'CI 失败', color: 'red', tone: 'danger', hint: '最近记录的 CI 失败或需要干预' },
  reviewing: { label: '评审中', color: 'blue', tone: 'brand', hint: '已有评审记录，尚未记录批准或修改请求' },
  ci_running: { label: 'CI 进行中', color: 'processing', tone: 'brand', hint: 'CI 排队或执行中' },
  verify: { label: '待确认合入', color: 'green', tone: 'success', hint: '已记录批准和 CI 通过，仍需确认合入条件' },
  ci_unknown: { label: 'CI 待核实', color: 'default', tone: 'neutral', hint: 'CI 已取消、缺少记录或结论不明确' },
} as const satisfies Record<PRWorkReason, { label: string; color: string; tone: string; hint: string }>
const reasonKeys = Object.keys(reasons) as PRWorkReason[]
const queuePath = '/pr-pipeline/kanban'
const pageSize = 20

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
  return keys.map(key => (
    <Tooltip key={key} title={reasons[key].hint}>
      <Tag color={reasons[key].color}>{reasons[key].label}</Tag>
    </Tooltip>
  ))
}

function WorkRows({ items, compact = false }: { items: PRWorkQueue['items']; compact?: boolean }) {
  const full = usePermissions()('pr.read')
  if (!items.length) return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="当前没有符合条件的待办 PR" />
  return (
    <ul className={`pr-work-rows${compact ? ' is-compact' : ''}`}>
      {items.map(pr => (
        <li key={pr.pr_number}>
          <Link to={full ? `/pr-pipeline/${pr.pr_number}` : `https://github.com/vllm-project/vllm-ascend/pull/${pr.pr_number}`} target={full ? undefined : "_blank"} rel="noreferrer" state={{ prOrigin: compact ? 'overview' : 'kanban' }}>
            <span className="pr-work-subject">
              <strong title={pr.title}>{pr.title}</strong>
              <span className="pr-work-meta">
                <span>#{pr.pr_number}</span>
                {!compact && <span>{pr.author}</span>}
                <span title={pr.base_branch ?? undefined}>{pr.base_branch || '—'}</span>
                {compact && <ReasonTags keys={pr.reasons} />}
              </span>
            </span>
            {!compact && <span className="pr-work-tags"><ReasonTags keys={pr.reasons} /></span>}
            <span className="pr-work-time" title={formatTimezone(pr.created_at)}>{fromTimezoneNow(pr.created_at)}创建</span>
            <ArrowRightOutlined />
          </Link>
        </li>
      ))}
    </ul>
  )
}

function ReasonChart({ queue, onFilter }: { queue: PRWorkQueue; onFilter?: (key: PRWorkReason) => void }) {
  const order = [...reasonKeys].sort((a, b) => queue.counts[b] - queue.counts[a])
  return (
    <section className="ws-section-card pr-work-card">
      <div className="ws-section-header">
        <h4 className="ws-section-title">待办原因 <Tooltip title="同一个 PR 可以有多个原因，总数按 PR 去重"><InfoCircleOutlined /></Tooltip></h4>
        <span className="pr-stage-total-pill">{queue.total.toLocaleString()} 个 PR</span>
      </div>
      {queue.total ? (
        <div className="pr-work-bars">
          {order.map(key => {
            const content = <>
              <span>{reasons[key].label}</span>
              <span className="pr-work-track"><span style={{ width: `${queue.counts[key] / queue.total * 100}%` }} /></span>
              <strong>{queue.counts[key].toLocaleString()}</strong>
            </>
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
  const { data, isLoading } = usePRWorkQueue({ base_branch: scope.base_branch, page, page_size: 4, reason })
  if (data === null) return fallback
  if (isLoading) return <LoadingState />
  if (!data) return <Alert type="error" showIcon message="当前待办读取失败，请刷新重试" />
  return (
    <div className="pr-overview ws-stack">
      <ActivitySummary scope={scope} queue={data} onDrillDown={onDrillDown} />
      <div className="ws-bento-7-5 pr-work-grid">
        <section className="ws-section-card pr-work-card">
          <div className="ws-section-header">
            <h4 className="ws-section-title">当前待办 <Tooltip title="按创建时间从早到晚排列，包含所选日期前创建且仍开启的非草稿 PR"><InfoCircleOutlined /></Tooltip></h4>
            {full ? <Link className="pr-inline-link" to={queuePath}>查看全部 <ArrowRightOutlined /></Link>
              : reason && <Tag closable onClose={() => { setReason(undefined); setPage(1) }}>{reasons[reason].label}</Tag>}
          </div>
          <WorkRows items={data.items} compact />
          {!full && data.matched > 4 && <Pagination current={page} pageSize={4} total={data.matched}
            showSizeChanger={false} onChange={setPage} className="pr-work-pagination" />}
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
  const [params, setParams] = useSearchParams()
  const reason = reasonKeys.find(key => key === params.get('reason'))
  const requested = Number(params.get('page'))
  const page = Number.isSafeInteger(requested) && requested > 0 ? requested : 1
  const { data, isLoading } = usePRWorkQueue({ base_branch: scope.base_branch, reason, page, page_size: pageSize })
  const select = (key?: PRWorkReason, current = 1) => {
    const next = new URLSearchParams()
    if (key) next.set('reason', key)
    if (current > 1) next.set('page', String(current))
    setParams(next, { replace: true })
  }
  if (data === null) return fallback
  return (
    <>
      <header className="pr-heading" aria-label="待办筛选">
        <PRBranchSelect branches={branches} value={scope.base_branch ?? []} onChange={values => {
          onBranchesChange(values)
          select(reason)
        }} />
        <PRRefreshButton view="kanban" disabled={isLoading} />
      </header>
      <section className="ws-section-card pr-work-card">
        <div className="pr-work-filters" role="group" aria-label="待办原因">
          {[undefined, ...reasonKeys].map(key => (
            <button type="button" key={key ?? 'all'} aria-pressed={reason === key} onClick={() => select(key)}>
              {key ? reasons[key].label : '全部非草稿'}
              <span>{(key ? data?.counts[key] : data?.total)?.toLocaleString() ?? '—'}</span>
            </button>
          ))}
        </div>
        {isLoading ? <LoadingState /> : data ? (
          <>
            <WorkRows items={data.items} />
            {(data.matched > pageSize || page > 1) && (
              <Pagination className="pr-work-pagination" current={page} total={data.matched} pageSize={pageSize}
                showSizeChanger={false} onChange={current => select(reason, current)} />
            )}
          </>
        ) : <Alert type="error" showIcon message="当前待办读取失败，请刷新重试" />}
      </section>
    </>
  )
}
