import PRPipelineActions, { PRBranchSelect, PRRefreshButton } from '../components/PRPipelineActions'
import { DeliveryOverview, WorkBoard } from './PRWorkQueue'
import { memo, useCallback, useDeferredValue, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { Alert, Button, Card, Table, Tag, Space, Spin, Typography, Avatar, Tooltip, Badge, Select, Input, Empty, Segmented } from 'antd'
import { prStageLabels as STAGE_LABELS, type PRPipelineView } from '../utils/prPipelineViews'
import { LoadingState } from '../components/LoadingFeedback'
import { PullRequestOutlined, ClockCircleOutlined, BranchesOutlined, CloseCircleOutlined, EditOutlined, InfoCircleOutlined, ArrowRightOutlined } from '@ant-design/icons'
import * as hooks from '../hooks/usePRPipeline'
import type { PullRequestResponse, PRPipelineContributor, PRScope } from '../services/prPipeline'
import { prToday, resolvePRFilters, type PRFilters } from '../utils/prPipelineFilters'
import { subscribeDayRollover } from '../hooks/useCurrentDay'
import { useChartPalette, chartTooltipStyle, type ChartPalette } from '../utils/chartPalette'
import { InlineSparkline } from '../components/charts/primitives'
import { formatTimezone, fromTimezoneNow } from '../utils/timezone'
import { EChartBox, type EChartsOption } from '../components/charts/EChartBox'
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
  open_count: '当前处于开启状态的 PR 总数（含草稿）',
  merged_count: '所选日期内创建、目前已合并的 PR',
  closed_count: '所选日期内创建、目前已关闭且未合并的 PR',
  draft_count: '当前处于草稿状态的 PR 数量',
  avg_first_review: '从 PR 创建到首次收到 Review 的平均时长',
  avg_merge: '从 PR 创建到合并的平均时长',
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

const stageColorFromPalette = (stage: string, p: ChartPalette): string => {
  switch (stage) {
    case 'submitted': return p.neutral
    case 'reviewing': return p.info
    case 'approved': return p.series[1]
    case 'ci_running': return p.warning
    case 'ci_passed': return p.success
    case 'ci_failed': return p.danger
    case 'merging': return p.brand
    case 'merged': return p.merged
    case 'closed': return p.textSecondary
    default: return p.neutral
  }
}

type DrillDownProps = {
  onDrillDown: (filters: DrillDownFilters) => void
}

const ACTIVE_STAGE_ORDER = [
  'submitted',
  'reviewing',
  'approved',
  'ci_running',
  'ci_passed',
  'ci_failed',
  'merging',
] as const

type ActiveStageKey = (typeof ACTIVE_STAGE_ORDER)[number]
type StageViewMode = 'mosaic' | 'sankey'

const MAJOR_STAGE_THRESHOLD = 0.02

interface ActiveStageEntry {
  stage: ActiveStageKey
  label: string
  count: number
  share: number
}

function formatSharePct(share: number): string {
  const pct = share * 100
  if (pct >= 0.1) return `${pct.toFixed(1)}%`
  return pct > 0 ? '<0.1%' : '0%'
}

interface PipelineSankeyModel {
  option: EChartsOption
  nodeFilters: Map<string, DrillDownFilters>
  linkFilters: Map<string, DrillDownFilters>
}

function buildPipelineSankeyModel(
  dist: Record<string, number>,
  activeTotal: number,
  palette: ChartPalette,
): PipelineSankeyModel {
  const visualFloor = Math.max(1, Math.round(activeTotal * 0.032))
  const visualWeight = (count: number) => Math.max(count, visualFloor)

  const passedLeaves: Array<{ stage: ActiveStageKey; count: number }> = (
    ['ci_passed', 'merging'] as const
  )
    .map((stage) => ({ stage, count: dist[stage] ?? 0 }))
    .filter((item) => item.count > 0)

  const earlyLeaves: Array<{ stage: ActiveStageKey; count: number }> = (
    ['submitted', 'reviewing', 'approved', 'ci_running'] as const
  )
    .map((stage) => ({ stage, count: dist[stage] ?? 0 }))
    .filter((item) => item.count > 0)

  const failedCount = dist.ci_failed ?? 0

  const nodes: Array<{ name: string; depth: number; itemStyle: { color: string } }> = []
  const links: Array<{ source: string; target: string; value: number }> = []
  const nodeCounts = new Map<string, number>()
  const linkCounts = new Map<string, number>()
  const nodeFilters = new Map<string, DrillDownFilters>()
  const linkFilters = new Map<string, DrillDownFilters>()

  const addNode = (name: string, depth: number, realCount: number, color: string, filter?: DrillDownFilters) => {
    nodes.push({ name, depth, itemStyle: { color } })
    nodeCounts.set(name, realCount)
    if (filter) nodeFilters.set(name, filter)
  }

  const addLink = (source: string, target: string, value: number, realCount: number, filter?: DrillDownFilters) => {
    links.push({ source, target, value })
    const key = `${source}\u0000${target}`
    linkCounts.set(key, realCount)
    if (filter) linkFilters.set(key, filter)
  }

  addNode('活跃 WIP', 0, activeTotal, palette.brand, { state: 'open' })

  if (passedLeaves.length > 0) {
    const groupReal = passedLeaves.reduce((sum, item) => sum + item.count, 0)
    const groupVisual = passedLeaves.reduce((sum, item) => sum + visualWeight(item.count), 0)
    const groupFilter: DrillDownFilters = { state: 'open', ci_status: 'success' }
    addNode('CI 已通过', 1, groupReal, palette.success, groupFilter)
    addLink('活跃 WIP', 'CI 已通过', groupVisual, groupReal, groupFilter)
    for (const item of passedLeaves) {
      const targetName = STAGE_LABELS[item.stage]
      const leafFilter: DrillDownFilters = { pipeline_stage: item.stage, state: 'open' }
      addNode(targetName, 2, item.count, stageColorFromPalette(item.stage, palette), leafFilter)
      addLink('CI 已通过', targetName, visualWeight(item.count), item.count, leafFilter)
    }
  }

  if (earlyLeaves.length > 0) {
    const groupReal = earlyLeaves.reduce((sum, item) => sum + item.count, 0)
    const groupVisual = earlyLeaves.reduce((sum, item) => sum + visualWeight(item.count), 0)
    // No single list filter matches this group. Only its leaves link to results.
    addNode('前期 / 运行', 1, groupReal, palette.info)
    addLink('活跃 WIP', '前期 / 运行', groupVisual, groupReal)
    for (const item of earlyLeaves) {
      const targetName = STAGE_LABELS[item.stage]
      const leafFilter: DrillDownFilters = { pipeline_stage: item.stage, state: 'open' }
      addNode(targetName, 2, item.count, stageColorFromPalette(item.stage, palette), leafFilter)
      addLink('前期 / 运行', targetName, visualWeight(item.count), item.count, leafFilter)
    }
  }

  if (failedCount > 0) {
    const failedVisual = visualWeight(failedCount)
    const failedFilter: DrillDownFilters = { pipeline_stage: 'ci_failed', state: 'open' }
    addNode('CI 异常', 1, failedCount, palette.danger, failedFilter)
    addLink('活跃 WIP', 'CI 异常', failedVisual, failedCount, failedFilter)
    addNode(STAGE_LABELS.ci_failed, 2, failedCount, palette.danger, failedFilter)
    addLink('CI 异常', STAGE_LABELS.ci_failed, failedVisual, failedCount, failedFilter)
  }

  const option: EChartsOption = {
    animation: false,
    tooltip: {
      trigger: 'item',
      confine: true,
      backgroundColor: palette.tooltipBg,
      borderColor: palette.tooltipBorder,
      borderWidth: 1,
      padding: [8, 12],
      extraCssText: 'border-radius:10px;font-variant-numeric:tabular-nums;',
      textStyle: { color: palette.text, fontSize: 12.5 },
      formatter: (params: unknown) => {
        const item = params as {
          dataType?: 'node' | 'edge'
          name?: string
          data?: { name?: string; source?: string; target?: string }
        }
        const isEdge = item.dataType === 'edge'
        const source = item.data?.source ?? ''
        const target = item.data?.target ?? ''
        const nodeName = item.data?.name ?? item.name ?? ''
        const count = isEdge
          ? (linkCounts.get(`${source}\u0000${target}`) ?? 0)
          : (nodeCounts.get(nodeName) ?? 0)
        const pct = activeTotal > 0 ? ((count / activeTotal) * 100).toFixed(1) : '0.0'
        const title = isEdge ? `${source} → ${target}` : nodeName
        return `
          <div style="font-variant-numeric:tabular-nums;line-height:1.5;">
            <div style="font-weight:600;color:${palette.text};margin-bottom:2px;">${title}</div>
            <div style="color:${palette.textSecondary};">
              <strong style="color:${palette.text};">${count.toLocaleString()}</strong> 个活跃 PR · 占活跃 ${pct}%
            </div>
            <div style="color:${palette.textTertiary};font-size:11px;margin-top:2px;">${(isEdge ? target : nodeName) === '前期 / 运行' ? '选择右侧阶段查看 PR' : '点击查看 PR 列表'}</div>
          </div>
        `
      },
    },
    series: [
      {
        type: 'sankey',
        left: 8,
        right: 148,
        top: 10,
        bottom: 10,
        nodeWidth: 10,
        nodeGap: 14,
        nodeAlign: 'justify',
        layoutIterations: 0,
        draggable: false,
        emphasis: { focus: 'adjacency' },
        lineStyle: {
          color: 'gradient',
          curveness: 0.45,
          opacity: palette.isDark ? 0.42 : 0.34,
        },
        label: {
          color: palette.text,
          fontSize: 12,
          formatter: (params: unknown) => {
            const p = params as { name?: string; data?: { name?: string } }
            const name = p.data?.name ?? p.name ?? ''
            const count = nodeCounts.get(name) ?? 0
            return `${name}  ${count.toLocaleString()}`
          },
        },
        data: nodes,
        links,
      },
    ],
  }

  return { option, nodeFilters, linkFilters }
}

const OverviewTab = memo(function OverviewTab({ scope, onDrillDown }: DrillDownProps & { scope: PRScope }) {
  const { data, isLoading } = hooks.usePRPipelineOverview(scope)
  const { data: trendsData, isError: trendError } = hooks.usePRPipelineTrends(scope)
  const palette = useChartPalette()
  const [stageView, setStageView] = useState<StageViewMode>('mosaic')
  const [hoveredStage, setHoveredStage] = useState<string | null>(null)

  const stageStats = useMemo(() => {
    const dist = data?.pipeline_stage_distribution ?? ({} as Record<string, number>)
    const activeEntries: ActiveStageEntry[] = ACTIVE_STAGE_ORDER.map((stage) => ({
      stage,
      label: STAGE_LABELS[stage] || stage,
      count: dist[stage] ?? 0,
      share: 0,
    }))
    const activeStageTotal = activeEntries.reduce((sum, item) => sum + item.count, 0)
    const normalizedActive = activeEntries.map((item) => ({
      ...item,
      share: activeStageTotal > 0 ? item.count / activeStageTotal : 0,
    }))

    const majorStages = normalizedActive
      .filter((item) => item.count > 0 && item.share >= MAJOR_STAGE_THRESHOLD)
      .sort((a, b) => b.count - a.count)

    const microStages = normalizedActive.filter(
      (item) => item.count === 0 || item.share < MAJOR_STAGE_THRESHOLD,
    )

    return { dist, activeStageTotal, majorStages, microStages }
  }, [data?.pipeline_stage_distribution])

  const trendSeries = useMemo(() => {
    const points = trendsData?.trends ?? []
    return {
      mergedSeries: points.map((pt) => pt.merged),
      openedSeries: points.map((pt) => pt.opened),
    }
  }, [trendsData?.trends])

  const sankeyModel = useMemo(
    () => (stageStats.activeStageTotal > 0
      ? buildPipelineSankeyModel(stageStats.dist, stageStats.activeStageTotal, palette)
      : null),
    [stageStats.dist, stageStats.activeStageTotal, palette],
  )

  const sankeyEvents = useMemo(
    () => ({
      click: (params: unknown) => {
        if (!sankeyModel) return
        const item = params as {
          dataType?: 'node' | 'edge'
          name?: string
          data?: { name?: string; source?: string; target?: string }
        }
        const filter = item.dataType === 'edge'
          ? sankeyModel.linkFilters.get(`${item.data?.source ?? ''}\u0000${item.data?.target ?? ''}`)
          : sankeyModel.nodeFilters.get(item.data?.name ?? item.name ?? '')
        if (filter) {
          onDrillDown(filter)
        }
      },
    }),
    [onDrillDown, sankeyModel],
  )

  if (isLoading) return <LoadingState />
  if (!data) return <ReadFailure />

  const { activeStageTotal, majorStages, microStages } = stageStats
  const stageColor = (stage: string) => stageColorFromPalette(stage, palette)
  const nonDraft = data.open_count - data.draft_count
  const finished = data.merged_count + data.closed_count
  const recentOpened = data.open_count + finished
  const recentMerged = data.merged_count
  const trendDates = trendsData?.trends
  const trendRange = trendDates?.length
    ? `${trendDates[0].date} 至 ${trendDates[trendDates.length - 1].date}（按北京时间、PR 创建日期分组）`
    : undefined
  const stats = [
    {
      title: '当前开启', key: 'open_count', icon: PullRequestOutlined, tone: 'brand',
      caption: `非草稿 ${nonDraft.toLocaleString()} 个`,
      filters: { state: 'open' },
    },
    {
      title: '其中草稿', key: 'draft_count', icon: EditOutlined, tone: 'warning',
      caption: data.open_count ? `占开启 PR 的 ${formatSharePct(data.draft_count / data.open_count)}` : '暂无开启 PR',
      filters: { state: 'open', is_draft: true },
    },
    {
      title: '已合并', key: 'merged_count', icon: BranchesOutlined, tone: 'success',
      caption: finished ? `占已完结 PR 的 ${formatSharePct(data.merged_count / finished)}` : '暂无已完结 PR',
      filters: { state: 'merged' },
    },
    {
      title: '已关闭', key: 'closed_count', icon: CloseCircleOutlined, tone: 'neutral',
      caption: '仅统计未合并的关闭记录',
      filters: { state: 'closed' },
    },
  ] as const

  const primaryStage = majorStages[0] ?? null
  const secondaryStages = majorStages.slice(1)
  const secondaryTotal = secondaryStages.reduce((sum, item) => sum + item.count, 0)

  const renderMosaicTile = (entry: ActiveStageEntry, variant: 'primary' | 'secondary' | 'compact') => {
    const isDimmed = hoveredStage !== null && hoveredStage !== entry.stage
    return (
      <button
        key={entry.stage}
        type="button"
        className={[
          'pr-mosaic-tile',
          `pr-mosaic-tile--${entry.stage}`,
          `pr-mosaic-tile--${variant}`,
          isDimmed ? 'is-dimmed' : '',
        ].filter(Boolean).join(' ')}
        style={{ flexGrow: Math.max(entry.count, 1) }}
        aria-label={`${entry.label}：${entry.count.toLocaleString()} 个活跃 PR，占活跃 ${formatSharePct(entry.share)}，点击查看列表`}
        onMouseEnter={() => setHoveredStage(entry.stage)}
        onMouseLeave={() => setHoveredStage(null)}
        onFocus={() => setHoveredStage(entry.stage)}
        onBlur={() => setHoveredStage(null)}
        onClick={() => onDrillDown({ pipeline_stage: entry.stage, state: 'open' })}
      >
        <div className="pr-mosaic-tile__head">
          <span className="pr-mosaic-tile__title">
            <span className="pr-stage-dot" style={{ background: stageColor(entry.stage) }} aria-hidden="true" />
            <span className="pr-stage-name">{entry.label}</span>
          </span>
          <ArrowRightOutlined rotate={-45} className="pr-mosaic-arrow" aria-hidden="true" />
        </div>
        <div className="pr-mosaic-tile__metrics">
          <strong className="pr-mosaic-tile__count">{entry.count.toLocaleString()}</strong>
          <span className="pr-mosaic-tile__share">占活跃 {formatSharePct(entry.share)}</span>
        </div>
      </button>
    )
  }

  return (
    <div className="pr-overview ws-stack">
      <div className="ws-kpi-band ws-kpi-band--cols-4 pr-volume-band" role="region" aria-label="PR 状态总览">
        {stats.map(({ title, key, caption, icon: Icon, tone, filters }) => (
          <button
            type="button"
            key={key}
            className={`ws-kpi-item ws-kpi-item--interactive ws-kpi-item--quiet pr-volume-item ws-kpi-item--${tone} pr-volume-item--${tone}`}
            aria-label={`查看${title}的 PR`}
            onClick={() => onDrillDown(filters)}
          >
            <span className="ws-kpi-label pr-volume-label">
              <span className="ws-kpi-dot" aria-hidden="true" />
              <MetricTitle title={title} definitionKey={key} />
              <Icon className="pr-volume-icon" aria-hidden="true" />
            </span>
            <span className="ws-kpi-value">{data[key].toLocaleString()}</span>
            <span className="ws-kpi-meta pr-volume-meta">
              <span>{caption}</span>
              <ArrowRightOutlined rotate={-45} className="pr-drill-arrow" aria-hidden="true" />
            </span>
          </button>
        ))}
      </div>

      <div className="ws-bento-7-5 pr-overview-bento">
        <section className="ws-section-card pr-stages" aria-label="流水线阶段分布">
          <div className="ws-section-header">
            <div className="ws-section-header__copy">
              <div className="pr-stages-title-row">
                <h4 className="ws-section-title">当前阶段分布</h4>
                <span className="pr-stage-total-pill">开启 {activeStageTotal.toLocaleString()}</span>
                {data.last_sync_at && (
                  <span className="pr-sync-time">
                    <ClockCircleOutlined /> 记录更新 {formatTimezone(data.last_sync_at, 'MM-DD HH:mm')}
                  </span>
                )}
              </div>
            </div>
            <div className="ws-section-actions">
              <Segmented
                size="small"
                aria-label="活跃阶段视图切换"
                value={stageView}
                onChange={(val) => setStageView(val as StageViewMode)}
                options={[
                  { label: '面积', value: 'mosaic' },
                  { label: '分组', value: 'sankey' },
                ]}
              />
            </div>
          </div>

          <div className="ws-section-body pr-stages-body">
            {activeStageTotal === 0 ? (
              <div className="pr-stages-empty">
                <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="当前无活跃在途 PR" />
              </div>
            ) : stageView === 'mosaic' ? (
              <div className="pr-mosaic" role="group" aria-label="活跃 PR 阶段面积分布">
                {primaryStage && renderMosaicTile(primaryStage, 'primary')}
                {secondaryStages.length > 0 && (
                  <div
                    className="pr-mosaic-stack"
                    style={{ flexGrow: Math.max(secondaryTotal, 1) }}
                  >
                    {secondaryStages.map((entry) =>
                      renderMosaicTile(
                        entry,
                        secondaryStages.length >= 4 ? 'compact' : 'secondary',
                      ),
                    )}
                  </div>
                )}
              </div>
            ) : (
              <div className="pr-sankey-wrap">
                {sankeyModel && (
                  <EChartBox
                    option={sankeyModel.option}
                    height={216}
                    onEvents={sankeyEvents}
                    ariaLabel="按当前 CI 状态和阶段分组的开启 PR"
                  />
                )}
              </div>
            )}

            {microStages.length > 0 && (
              <div className="pr-micro-rail" role="group" aria-label="其余活跃阶段">
                <span className="pr-micro-rail__label">其余活跃</span>
                <div className="pr-micro-rail__pills">
                  {microStages.map((entry) => (
                    <button
                      key={entry.stage}
                      type="button"
                      className={entry.count > 0 ? 'pr-micro-pill pr-micro-pill--nonzero' : 'pr-micro-pill'}
                      onClick={() => onDrillDown({ pipeline_stage: entry.stage, state: 'open' })}
                    >
                      <span className="pr-stage-dot" style={{ background: stageColor(entry.stage) }} aria-hidden="true" />
                      <span>{entry.label}</span>
                      <strong>{entry.count.toLocaleString()}</strong>
                    </button>
                  ))}
                </div>
              </div>
            )}

          </div>
          <div className="ws-section-footer pr-stage-footer">
            <span>每个 PR 只计一个阶段，CI 结果仅供参考</span>
            <Link className="pr-inline-link" to="/pr-pipeline/kanban">待办看板 <ArrowRightOutlined /></Link>
          </div>
        </section>

        <section className="ws-section-card pr-velocity-card" aria-label="交付效率">
          <div className="ws-section-header">
            <h4 className="ws-section-title">交付效率</h4>
          </div>
          <div className="ws-section-body pr-velocity-body">
            {trendError && <Alert type="warning" showIcon message="每日趋势读取失败，可点击刷新重试" />}
            <div className="pr-velocity-grid">
              {[
                { title: '创建 PR', value: recentOpened, series: trendSeries.openedSeries, tone: 'brand' as const, caption: '含草稿和已完结 PR' },
                { title: '其中已合并', value: recentMerged, series: trendSeries.mergedSeries, tone: 'success' as const, caption: '按创建日期归组' },
              ].map(({ title, value, series, tone, caption }) => (
                <div key={title} className={`pr-velocity-cell pr-velocity-cell--${tone}`}>
                  <span className="ws-kpi-label pr-velocity-label">{title}</span>
                  <div className="pr-velocity-value-wrap">
                    <span className="ws-kpi-value pr-velocity-value">{value.toLocaleString()}</span>
                    {series.length > 1 && (
                      <Tooltip title={trendRange}>
                        <span className="pr-trend">
                          <InlineSparkline values={series} tone={tone} width={82} height={28} ariaLabel={`${title}趋势，${trendRange}`} />
                        </span>
                      </Tooltip>
                    )}
                  </div>
                  <span className="ws-kpi-meta pr-velocity-meta">{caption}</span>
                </div>
              ))}
              {scope.legacy ? (
                <>
                  <div className="pr-velocity-cell">
                    <span className="ws-kpi-label pr-velocity-label">已完结</span>
                    <span className="ws-kpi-value pr-velocity-value">{finished.toLocaleString()}</span>
                    <span className="ws-kpi-meta pr-velocity-meta">已合并和未合并关闭</span>
                  </div>
                  <div className="pr-velocity-cell">
                    <span className="ws-kpi-label pr-velocity-label">完结率</span>
                    <span className="ws-kpi-value pr-velocity-value">{recentOpened ? formatSharePct(finished / recentOpened) : '—'}</span>
                    <span className="ws-kpi-meta pr-velocity-meta">已完结占创建总数的比例</span>
                  </div>
                </>
              ) : (
                <>
                  <div className="pr-velocity-cell">
                    <span className="ws-kpi-label pr-velocity-label"><MetricTitle title="平均首次评审耗时" definitionKey="avg_first_review" /></span>
                    <span className="ws-kpi-value pr-velocity-value">{formatHours(data.avg_time_to_first_review_hours)}</span>
                    <span className="ws-kpi-meta pr-velocity-meta">期间创建且已评审</span>
                  </div>
                  <div className="pr-velocity-cell">
                    <span className="ws-kpi-label pr-velocity-label"><MetricTitle title="平均合入耗时" definitionKey="avg_merge" /></span>
                    <span className="ws-kpi-value pr-velocity-value">{formatHours(data.avg_time_to_merge_hours)}</span>
                    <span className="ws-kpi-meta pr-velocity-meta">期间创建且已合并</span>
                  </div>
                </>
              )}
            </div>
          </div>
          <div className="ws-section-footer pr-stage-footer">
            <button type="button" className="pr-backlog" onClick={() => onDrillDown({ state: 'open', is_draft: false })}>
              <span>查看开启中的非草稿 PR</span>
              <span>{nonDraft.toLocaleString()} 个 <ArrowRightOutlined /></span>
            </button>
            <Link className="pr-inline-link" to="/pr-pipeline/metrics">效能分析 <ArrowRightOutlined /></Link>
          </div>
        </section>
      </div>
    </div>
  )
})

interface KanbanTabProps {
  kanbanState: string
  onKanbanStateChange: (value: string) => void
  includeDraft: boolean
  onIncludeDraftChange: (value: boolean) => void
  onDrillDown: (filters: DrillDownFilters) => void
}

const KANBAN_LIMIT = 20
const KANBAN_STATE_OPTIONS = [
  { value: 'open', label: '开启' },
  { value: 'all', label: '全部' },
]

const KANBAN_DRAFT_OPTIONS = [
  { value: 'no', label: '否' },
  { value: 'yes', label: '是' },
]

const KanbanTab = memo(function KanbanTab({
  kanbanState,
  onKanbanStateChange,
  includeDraft,
  onIncludeDraftChange,
  onDrillDown,
}: KanbanTabProps) {
  const navigate = useNavigate()
  const palette = useChartPalette()
  const { data, isLoading } = hooks.usePRPipelineKanban(kanbanState, includeDraft, KANBAN_LIMIT)

  const handleCardClick = useCallback(
    (prNumber: number) => {
      navigate(`/pr-pipeline/${prNumber}`, { state: { prOrigin: 'kanban' } })
    },
    [navigate],
  )

  const { visibleColumns, visiblePRCount } = useMemo(() => {
    if (!data) return { visibleColumns: [] as Array<(typeof STAGE_COLUMNS)[number]>, visiblePRCount: 0 }
    const cols = STAGE_COLUMNS.filter((stage) => {
      const prs = data[stage] || []
      return !(prs.length === 0 && kanbanState === 'open' && stage !== 'submitted')
    })
    const count = cols.reduce((sum, stage) => sum + (data[stage]?.length || 0), 0)
    return { visibleColumns: cols, visiblePRCount: count }
  }, [data, kanbanState])

  const stageColor = (stage: string) => stageColorFromPalette(stage, palette)

  return (
    <div className="ws-stack pr-list-view">
      <div className="ws-command-bar ws-command-bar--subtle pr-toolbar">
        <div className="ws-command-bar__start">
          <Select
            aria-label="PR 状态"
            value={kanbanState}
            onChange={onKanbanStateChange}
            style={{ width: 120 }}
            options={KANBAN_STATE_OPTIONS}
          />
          <Space>
            <Text>包含草稿：</Text>
            <Select
              aria-label="包含草稿"
              value={includeDraft ? 'yes' : 'no'}
              onChange={(v) => onIncludeDraftChange(v === 'yes')}
              style={{ width: 80 }}
              options={KANBAN_DRAFT_OPTIONS}
            />
          </Space>
        </div>
        <div className="ws-command-bar__end">
          {data && (
            <Text type="secondary" className="pr-num">
              展示 {visiblePRCount} 个 PR，每个阶段最多 {KANBAN_LIMIT} 个
            </Text>
          )}
          <PRRefreshButton view="kanban" disabled={isLoading} />
        </div>
      </div>

      {isLoading ? (
        <LoadingState />
      ) : !data ? (
        <ReadFailure />
      ) : visiblePRCount === 0 ? (
        <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="当前筛选条件下没有 PR" />
      ) : (
        <div className="pr-kanban-board">
          {visibleColumns.map((stage) => {
            const prs = data[stage] || []
            return (
              <div key={stage} className="pr-kanban-col">
                <div
                  className="pr-kanban-col-head"
                  style={{
                    fontWeight: 600,
                    fontSize: 14,
                    backgroundColor: `color-mix(in oklab, ${stageColor(stage)} 12%, var(--surface-raised))`,
                    borderTop: `3px solid ${stageColor(stage)}`,
                  }}
                >
                  <Tag color={PIPELINE_STAGE_COLORS[stage]} style={{ fontSize: 13 }}>
                    {STAGE_LABELS[stage]}
                  </Tag>
                  <Button
                    type="text"
                    size="small"
                    aria-label={`查看${STAGE_LABELS[stage]}的全部 PR`}
                    onClick={() => onDrillDown({
                      pipeline_stage: stage,
                      state: kanbanState === 'open' ? 'open' : undefined,
                      is_draft: includeDraft ? undefined : false,
                    })}
                  >
                    {prs.length === KANBAN_LIMIT ? '查看全部' : prs.length} <ArrowRightOutlined />
                  </Button>
                </div>
                <div className="pr-kanban-col-body">
                  {prs.length === 0 && (
                    <Text
                      type="secondary"
                      style={{ display: 'block', textAlign: 'center', padding: 24, color: 'var(--text-tertiary)' }}
                    >
                      暂无 PR
                    </Text>
                  )}
                  {prs.map((pr: PullRequestResponse) => (
                    <div
                      key={pr.id}
                      role="button"
                      tabIndex={0}
                      className="pr-kanban-card"
                      style={{ padding: 12 }}
                      onClick={() => handleCardClick(pr.pr_number)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' || e.key === ' ') {
                          e.preventDefault()
                          handleCardClick(pr.pr_number)
                        }
                      }}
                    >
                      <div
                        title={pr.title}
                        style={{
                          marginBottom: 4,
                          fontWeight: 600,
                          color: 'var(--text-primary)',
                          overflow: 'hidden',
                          textOverflow: 'ellipsis',
                          whiteSpace: 'nowrap',
                        }}
                      >
                        {pr.title}
                      </div>
                      <div style={{ marginBottom: 4, display: 'flex', alignItems: 'center', gap: 4 }}>
                        <Avatar size={16} src={pr.author_avatar_url}>
                          {pr.author?.[0]?.toUpperCase()}
                        </Avatar>
                        <span style={{ fontSize: 12, color: 'var(--text-primary)' }}>#{pr.pr_number}</span>
                        <span style={{ fontSize: 12, color: 'var(--text-secondary)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{pr.author}</span>
                      </div>
                      <div style={{ marginBottom: 4, display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                        {pr.base_branch && <Tag title="目标分支">{pr.base_branch}</Tag>}
                        {pr.is_draft && <Tag color="gold" style={{ fontSize: 11, marginInlineEnd: 0 }}>草稿</Tag>}
                        {pr.review_status && (
                          <Tag color={REVIEW_STATUS_COLORS[pr.review_status] || 'default'} style={{ fontSize: 11, marginInlineEnd: 0 }}>
                            {REVIEW_STATUS_LABELS[pr.review_status] || pr.review_status}
                          </Tag>
                        )}
                        {pr.ci_status && (
                          <Tag color={CI_STATUS_COLORS[pr.ci_status] || 'default'} style={{ fontSize: 11, marginInlineEnd: 0 }}>
                            {CI_STATUS_LABELS[pr.ci_status] || pr.ci_status}
                          </Tag>
                        )}
                        {pr.labels?.slice(0, 2).map((label: string) => (
                          <Tag key={label} style={{ fontSize: 11, marginInlineEnd: 0 }}>{label}</Tag>
                        ))}
                      </div>
                      <span style={{ fontSize: 11, color: 'var(--text-tertiary)' }}>
                        {fromTimezoneNow(pr.created_at)}创建
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
})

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
    ? { all_time: true, base_branch: branches, legacy: filters.scope?.legacy }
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
              legacy={branchQuery.data.legacy}
              value={branches ?? []}
              onChange={values => {
                const scoped = filters.scope ?? { all_time: true as const }
                const scope = scoped.all_time && !values.length ? undefined : {
                  ...scoped, base_branch: values.length ? values : undefined,
                  legacy: branchQuery.data.legacy || undefined,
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
  const legacy = Boolean(branchQuery.data?.legacy)
  const collaboration = !legacy && view?.id === 'metrics' && new URLSearchParams(location.search).get('tab') === 'collaboration'
  const { scope, range } = useMemo(() => {
    const selection = resolvePRFilters(filters, today)
    if (legacy) selection.scope.legacy = true
    return selection
  }, [filters, today, legacy])
  const [kanbanState, setKanbanState] = useState('open')
  const [kanbanIncludeDraft, setKanbanIncludeDraft] = useState(false)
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
    : view.id === 'kanban' && !legacy
      ? ' pr-board--viewport pr-board--kanban'
      : collaboration
        ? ' pr-board--viewport pr-board--contributors'
        : ''

  const overview = <OverviewTab scope={scope} onDrillDown={handleDrillDown} />
  const stages = (
    <KanbanTab
      kanbanState={kanbanState}
      onKanbanStateChange={setKanbanState}
      includeDraft={kanbanIncludeDraft}
      onIncludeDraftChange={setKanbanIncludeDraft}
      onDrillDown={handleDrillDown}
    />
  )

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
          legacy={legacy}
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
        legacy ? overview : <DeliveryOverview scope={scope} fallback={overview} onDrillDown={handleDrillDown} />
      )}
      {view.id === 'kanban' && branchQuery.data && (
        legacy ? stages : <WorkBoard scope={scope} branches={branchQuery.data.branches} fallback={stages}
          onBranchesChange={branches => setFilters(current => ({ ...current, branches }))} />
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
