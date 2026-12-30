import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { QueryFailure } from './QueryFailure'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AppstoreOutlined,
  CloudSyncOutlined,
  DeleteOutlined,
  HistoryOutlined,
  RedoOutlined,
  ReloadOutlined,
  RestOutlined,
  SettingOutlined,
  UnorderedListOutlined,
} from '@ant-design/icons'
import {
  Button,
  Checkbox,
  DatePicker,
  InputNumber,
  Modal,
  Popconfirm,
  Segmented,
  Select,
  Space,
  Switch,
  Table,
  Tag,
  Tooltip,
  Typography,
  message,
} from 'antd'
import dayjs, { type Dayjs } from 'dayjs'
import {
  useDeleteWorkflowStatusRuns,
  useRefreshWorkflowRun,
  useRerunWorkflowFailedJobs,
  useSyncProgress,
  useWorkflowStatusBranchCards,
  useWorkflowStatusRuns,
} from '../hooks/useCI'
import { useCurrentDay } from '../hooks/useCurrentDay'
import { usePermissions } from '../hooks/usePermissions'
import {
  getWorkflowStatusCategoryLabel,
  refreshActiveWorkflowRuns,
  triggerWorkflowStatusSync,
  type WorkflowStatusCategory,
  type WorkflowStatusRun,
} from '../services/ci'
import { getMyActionsPermission } from '../services/workflowActions'
import { formatTimezone } from '../utils/timezone'
import type { CIDatePreset } from './CIDateRefreshBar'
import {
  buildBranchFilterOptions,
  normalizeSelectedBranches,
  parseUrlBranches,
  serializeUrlBranches,
} from './workflowBranchFilter'
import { getDateRangeForPreset } from './workflowDateRanges'
import WorkflowBranchArchivesDrawer from './WorkflowBranchArchivesDrawer'
import WorkflowBranchCardsView from './WorkflowBranchCardsView'
import WorkflowDeletedDrawer from './WorkflowDeletedDrawer'
import { RefreshButton, RefreshLayout } from '../pages/daily-pipeline/shared/DailyTableRefreshLayout'

const { Text } = Typography

type WorkflowStatusViewMode = 'list' | 'branch'

const CATEGORY_OPTIONS: WorkflowStatusCategory[] = ['PR', 'Daily', 'scheduled', 'Weekly', 'Image']
const DEFAULT_CATEGORIES: WorkflowStatusCategory[] = []
const AUTO_REFRESH_STORAGE_KEY = 'ci-workflow-status-auto-refresh'
const REFRESH_INTERVAL_STORAGE_KEY = 'ci-workflow-status-refresh-interval'
const VIEW_MODE_STORAGE_KEY = 'ci-workflow-status-view-mode'
const CATEGORIES_STORAGE_KEY = 'ci-workflow-status-categories'
const DATE_PRESET_STORAGE_KEY = 'ci-workflow-status-date-preset'

const CATEGORY_COLORS: Record<WorkflowStatusCategory, string> = {
  PR: 'blue',
  Daily: 'cyan',
  scheduled: 'purple',
  Weekly: 'geekblue',
  Image: 'magenta',
  Other: 'default',
}

const readStoredNumber = (key: string, fallback: number) => {
  if (typeof window === 'undefined') return fallback
  const parsed = Number(window.localStorage.getItem(key))
  return Number.isFinite(parsed) && parsed > 0 ? parsed : fallback
}

const readStoredBoolean = (key: string, fallback: boolean) => {
  if (typeof window === 'undefined') return fallback
  const stored = window.localStorage.getItem(key)
  return stored === null ? fallback : stored === 'true'
}

const readStoredCategories = (): WorkflowStatusCategory[] => {
  if (typeof window === 'undefined') return DEFAULT_CATEGORIES
  try {
    const raw = window.localStorage.getItem(CATEGORIES_STORAGE_KEY)
    if (!raw) return DEFAULT_CATEGORIES
    const parsed = JSON.parse(raw) as unknown
    if (!Array.isArray(parsed)) return DEFAULT_CATEGORIES
    const valid = new Set<string>(CATEGORY_OPTIONS)
    return parsed.filter((item): item is WorkflowStatusCategory => typeof item === 'string' && valid.has(item))
  } catch {
    return DEFAULT_CATEGORIES
  }
}

const parseUrlCategories = (raw: string | null): WorkflowStatusCategory[] | null => {
  if (raw === null) return null
  const valid = new Set<string>(CATEGORY_OPTIONS)
  return raw
    .split(',')
    .map((item) => item.trim())
    .filter((item): item is WorkflowStatusCategory => valid.has(item))
}

type WorkflowDatePreset = CIDatePreset | 'custom'

type ParsedWorkflowDateFilter = {
  preset: WorkflowDatePreset
  customRange: [Dayjs | null, Dayjs | null]
}

const isValidDatePreset = (value: string | null): value is CIDatePreset => (
  value === 'today' || value === '7d' || value === '30d' || value === 'all'
)

const parseUrlDateFilter = (params: URLSearchParams): ParsedWorkflowDateFilter | null => {
  const preset = params.get('preset')
  if (isValidDatePreset(preset)) {
    return { preset, customRange: [null, null] }
  }
  const startRaw = params.get('start')
  const endRaw = params.get('end')
  if (startRaw || endRaw) {
    const start = startRaw ? dayjs(startRaw) : null
    const end = endRaw ? dayjs(endRaw) : null
    return {
      preset: 'custom',
      customRange: [
        start && start.isValid() ? start.startOf('day') : null,
        end && end.isValid() ? end.endOf('day') : null,
      ],
    }
  }
  return null
}

const readStoredDateFilter = (): ParsedWorkflowDateFilter => {
  if (typeof window === 'undefined') return { preset: 'all', customRange: [null, null] }
  try {
    const preset = window.localStorage.getItem(DATE_PRESET_STORAGE_KEY)
    if (isValidDatePreset(preset)) {
      return { preset, customRange: [null, null] }
    }
    return { preset: 'all', customRange: [null, null] }
  } catch {
    return { preset: 'all', customRange: [null, null] }
  }
}

const persistDatePreset = (preset: CIDatePreset) => {
  try {
    window.localStorage.setItem(DATE_PRESET_STORAGE_KEY, preset)
  } catch {
    // Ignore storage quota / private-mode errors
  }
}

function renderConclusionTag(run: WorkflowStatusRun) {
  const conclusion = run.conclusion
  const color = conclusion === 'success'
    ? 'success'
    : conclusion === 'failure'
      ? 'error'
      : conclusion === 'cancelled'
        ? 'default'
        : run.status !== 'completed'
          ? 'processing'
          : 'default'
  return <Tag color={color} title={conclusion === 'failure' ? '失败' : undefined}>{conclusion || '--'}</Tag>
}

function renderStatusTag(run: WorkflowStatusRun) {
  const color = run.status === 'in_progress'
    ? 'processing'
    : run.status === 'queued' || run.status === 'waiting'
      ? 'warning'
      : run.conclusion === 'success'
        ? 'success'
        : run.conclusion === 'failure'
          ? 'error'
          : 'default'
  return <Tag color={color}>{run.status || '--'}</Tag>
}

function renderCases(run: WorkflowStatusRun) {
  const cases = run.cases
  if (!cases) return <Text type="secondary">--</Text>
  return (
    <Tooltip
      title={`总用例 ${cases.total}，成功 ${cases.success}，失败 ${cases.failure}，进行中 ${cases.in_progress}，跳过 ${cases.skipped}`}
    >
      <Space size={2} style={{ fontVariantNumeric: 'tabular-nums' }}>
        <span>{cases.total}</span>
        <span style={{ color: 'var(--status-success)' }}>/✓{cases.success}</span>
        {cases.failure > 0 && <span style={{ color: 'var(--status-danger)' }}>/✗{cases.failure}</span>}
        {cases.in_progress > 0 && <span style={{ color: 'var(--status-warning)' }}>/↻{cases.in_progress}</span>}
        {cases.skipped > 0 && <span style={{ color: 'var(--text-tertiary)' }}>/⊘{cases.skipped}</span>}
      </Space>
    </Tooltip>
  )
}

export default function WorkflowStatusPanel() {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const [searchParams, setSearchParams] = useSearchParams()
  const [viewMode, setViewMode] = useState<WorkflowStatusViewMode>(() => {
    const urlView = searchParams.get('view')
    if (urlView === 'list' || urlView === 'branch') return urlView
    if (typeof window === 'undefined') return 'list'
    return window.localStorage.getItem(VIEW_MODE_STORAGE_KEY) === 'branch' ? 'branch' : 'list'
  })
  const [initialDateFilter] = useState<ParsedWorkflowDateFilter>(() => (
    parseUrlDateFilter(searchParams) ?? readStoredDateFilter()
  ))
  const [datePreset, setDatePreset] = useState<WorkflowDatePreset>(initialDateFilter.preset)
  const [customDateRange, setCustomDateRange] = useState<[Dayjs | null, Dayjs | null]>(initialDateFilter.customRange)
  const { currentDay, syncCurrentDay } = useCurrentDay()
  const dateRange = useMemo<[Dayjs | null, Dayjs | null]>(() => {
    if (datePreset === 'custom') return customDateRange
    return getDateRangeForPreset(datePreset, dayjs(currentDay)) ?? [null, null]
  }, [currentDay, customDateRange, datePreset])
  const [categories, setCategories] = useState<WorkflowStatusCategory[]>(() => (
    parseUrlCategories(searchParams.get('categories')) ?? readStoredCategories()
  ))
  const [branches, setBranches] = useState<string[]>(() => (
    parseUrlBranches(searchParams.get('branch'))
  ))
  const branchSelectId = useId()
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [autoRefresh, setAutoRefresh] = useState(() => readStoredBoolean(AUTO_REFRESH_STORAGE_KEY, false))
  const [refreshInterval, setRefreshInterval] = useState(() => (
    Math.min(6000, Math.max(5, readStoredNumber(REFRESH_INTERVAL_STORAGE_KEY, 30)))
  ))
  const [refreshingRunId, setRefreshingRunId] = useState<number | null>(null)
  const [rerunningRunId, setRerunningRunId] = useState<number | null>(null)
  const [selectedRunIds, setSelectedRunIds] = useState<number[]>([])
  const [syncing, setSyncing] = useState(false)
  const [syncTaskId, setSyncTaskId] = useState<number | null>(null)
  const [archivesOpen, setArchivesOpen] = useState(false)
  const [deletedDrawerOpen, setDeletedDrawerOpen] = useState(false)
  const syncStartedAtRef = useRef<number>(0)
  const [modal, modalHolder] = Modal.useModal()
  const can = usePermissions()
  const full = can('ci.workflow.read')
  const canSync = can('ci.workflow.refresh')
  const canRerunFailed = can('ci.workflow.rerun_failed')
  const canDelete = can('ci.workflow.delete')
  const showActions = canSync || canRerunFailed || canDelete
  const actionsPermissionQuery = useQuery({
    queryKey: ['workflow-actions-permission'],
    queryFn: getMyActionsPermission,
    enabled: canRerunFailed,
  })
  const canOperateActions = canRerunFailed && !actionsPermissionQuery.isError && actionsPermissionQuery.data === true

  const branchParam = useMemo(() => serializeUrlBranches(branches), [branches])

  const queryParams = useMemo(() => ({
    start_time: dateRange[0] ? dateRange[0].startOf('day').toISOString() : undefined,
    end_time: dateRange[1] ? dateRange[1].endOf('day').toISOString() : undefined,
    categories: categories.length > 0 ? categories.join(',') : undefined,
    branch: branchParam ?? undefined,
    page,
    page_size: pageSize,
  }), [branchParam, categories, dateRange, page, pageSize])

  const branchQueryParams = useMemo(() => ({
    start_time: dateRange[0] ? dateRange[0].startOf('day').toISOString() : undefined,
    end_time: dateRange[1] ? dateRange[1].endOf('day').toISOString() : undefined,
    branch: branchParam ?? undefined,
  }), [branchParam, dateRange])

  const runsQuery = useWorkflowStatusRuns(queryParams, viewMode === 'list')
  const branchCardsQuery = useWorkflowStatusBranchCards(branchQueryParams, viewMode === 'branch')
  const syncProgressQuery = useSyncProgress(syncing, syncTaskId)
  const refreshMutation = useRefreshWorkflowRun()
  const rerunMutation = useRerunWorkflowFailedJobs()
  const deleteMutation = useDeleteWorkflowStatusRuns()

  useEffect(() => {
    window.localStorage.setItem(VIEW_MODE_STORAGE_KEY, viewMode)
  }, [viewMode])

  useEffect(() => {
    window.localStorage.setItem(AUTO_REFRESH_STORAGE_KEY, String(autoRefresh))
  }, [autoRefresh])

  useEffect(() => {
    window.localStorage.setItem(REFRESH_INTERVAL_STORAGE_KEY, String(refreshInterval))
  }, [refreshInterval])

  useEffect(() => {
    try {
      window.localStorage.setItem(CATEGORIES_STORAGE_KEY, JSON.stringify(categories))
    } catch {
      // Ignore storage quota / private-mode errors
    }
  }, [categories])

  // Keep shareable view/category/date filters reflected in the URL without stacking history entries.
  // Relative presets persist `?preset=today|7d|30d` so F5 refresh and bookmarks stay dynamic across days;
  // only explicit custom ranges write fixed `start`/`end` dates.
  useEffect(() => {
    const presetStr = datePreset !== 'custom' && datePreset !== 'all' ? datePreset : null
    const startStr = datePreset === 'custom' && customDateRange[0] ? customDateRange[0].format('YYYY-MM-DD') : null
    const endStr = datePreset === 'custom' && customDateRange[1] ? customDateRange[1].format('YYYY-MM-DD') : null
    const categoriesStr = categories.length > 0 ? categories.join(',') : null
    const branchStr = branchParam
    const viewStr = viewMode === 'branch' ? 'branch' : null

    const currentView = searchParams.get('view')
    const currentCategories = searchParams.get('categories')
    const currentBranch = searchParams.get('branch')
    const currentStart = searchParams.get('start')
    const currentEnd = searchParams.get('end')
    const currentPreset = searchParams.get('preset')

    if (
      currentView === viewStr
      && currentCategories === categoriesStr
      && currentBranch === branchStr
      && currentStart === startStr
      && currentEnd === endStr
      && currentPreset === presetStr
    ) {
      return
    }

    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev)
        if (presetStr) next.set('preset', presetStr)
        else next.delete('preset')
        if (viewStr) next.set('view', viewStr)
        else next.delete('view')
        if (categoriesStr) next.set('categories', categoriesStr)
        else next.delete('categories')
        if (branchStr) next.set('branch', branchStr)
        else next.delete('branch')
        if (startStr) next.set('start', startStr)
        else next.delete('start')
        if (endStr) next.set('end', endStr)
        else next.delete('end')
        return next
      },
      { replace: true },
    )
  }, [branchParam, categories, customDateRange, datePreset, searchParams, setSearchParams, viewMode])

  const refetchRuns = runsQuery.refetch
  const refetchBranchCards = branchCardsQuery.refetch
  const refetchActiveView = viewMode === 'branch' ? refetchBranchCards : refetchRuns

  const syncProgress = syncProgressQuery.data
  useEffect(() => {
    if (!syncing || !syncProgress) return
    if (syncTaskId !== null && syncProgress.task_id !== syncTaskId) return
    const taskStatus = (syncProgress.status || '').toLowerCase()
    if (taskStatus === 'completed') {
      setSyncing(false)
      setSyncTaskId(null)
      void queryClient.invalidateQueries({ queryKey: ['ci-workflow-status'] })
      void queryClient.invalidateQueries({ queryKey: ['ci-workflow-status-branch-cards'] })
      void queryClient.invalidateQueries({ queryKey: ['daily-failures'] })
      void queryClient.invalidateQueries({ queryKey: ['daily-failures-page'] })
      void refetchActiveView()
      const collected = syncProgress.total_collected ?? 0
      message.success(collected > 0 ? `同步完成，采集 ${collected} 条并已刷新` : '同步完成，数据已刷新')
      return
    }
    if (taskStatus === 'failed' || taskStatus === 'dead') {
      setSyncing(false)
      setSyncTaskId(null)
      message.error(`同步采集失败：${syncProgress.error_message || '请稍后重试'}`)
      return
    }
    if (syncStartedAtRef.current > 0 && Date.now() - syncStartedAtRef.current > 5 * 60_000) {
      setSyncing(false)
      setSyncTaskId(null)
      message.warning('同步仍在后台执行，可稍后点击刷新查看最新数据')
    }
  }, [queryClient, refetchActiveView, syncProgress, syncTaskId, syncing])

  const handleSyncNow = async () => {
    if (!canSync || syncing) return
    setSyncing(true)
    syncStartedAtRef.current = Date.now()
    try {
      const res = await triggerWorkflowStatusSync()
      setSyncTaskId(res.task_id ?? null)
      if (res.already_running) {
        message.info(res.message || '已有采集任务正在执行，完成后将自动刷新')
      } else {
        message.info(res.message || '已触发立即采集，入库完成后将自动刷新')
      }
    } catch (error) {
      setSyncing(false)
      setSyncTaskId(null)
      const detail = (error as { response?: { data?: { detail?: string } } }).response?.data?.detail
      message.error(detail || '触发同步采集失败')
    }
  }

  const syncButtonLabel = useMemo(() => {
    if (!syncing) return '同步'
    if (
      syncProgress
      && (syncTaskId === null || syncProgress.task_id === syncTaskId)
      && (syncProgress.total_workflows ?? 0) > 0
    ) {
      return `同步中 ${syncProgress.completed_workflows ?? 0}/${syncProgress.total_workflows}`
    }
    return '同步中...'
  }, [syncProgress, syncTaskId, syncing])
  const autoUpdatingRef = useRef(false)
  useEffect(() => {
    if (!autoRefresh) return undefined
    let active = true
    const runAutoCycle = async () => {
      if (document.hidden || autoUpdatingRef.current) return
      autoUpdatingRef.current = true
      const nextDay = syncCurrentDay()
      try {
        const res = canSync ? await refreshActiveWorkflowRuns() : undefined
        if (active && res && res.updated > 0) {
          void queryClient.invalidateQueries({ queryKey: ['daily-failures'] })
          void queryClient.invalidateQueries({ queryKey: ['daily-failures-page'] })
        }
      } catch {
        // Ignore transient GitHub update failures and still refresh DB view
      } finally {
        autoUpdatingRef.current = false
      }
      if (active && nextDay === currentDay) {
        void refetchActiveView()
      }
    }
    const timer = window.setInterval(() => {
      void runAutoCycle()
    }, refreshInterval * 1000)
    return () => {
      active = false
      window.clearInterval(timer)
    }
  }, [canSync, autoRefresh, currentDay, queryClient, refreshInterval, refetchActiveView, syncCurrentDay])

  const visibleRuns = runsQuery.data?.items || []
  const totalRuns = runsQuery.data?.total ?? 0
  const availableBranches = viewMode === 'branch'
    ? (branchCardsQuery.data?.branches ?? runsQuery.data?.branches)
    : (runsQuery.data?.branches ?? branchCardsQuery.data?.branches)
  const branchOptions = useMemo(
    () => buildBranchFilterOptions(availableBranches, branches),
    [availableBranches, branches],
  )

  const handleRefreshRun = async (run: WorkflowStatusRun) => {
    if (!canSync) return
    if (run.status === 'completed' && run.conclusion === 'success') {
      return
    }
    if (run.category === 'Image') {
      await runsQuery.refetch()
      return
    }
    setRefreshingRunId(run.run_id)
    try {
      await refreshMutation.mutateAsync(run.run_id)
      void queryClient.invalidateQueries({ queryKey: ['daily-failures'] })
      void queryClient.invalidateQueries({ queryKey: ['daily-failures-page'] })
      message.success(`Run ${run.run_id} 已更新`)
    } catch (error) {
      const detail = (error as { response?: { data?: { detail?: string } } }).response?.data?.detail
      message.error(detail || `Run ${run.run_id} 更新失败`)
    } finally {
      setRefreshingRunId(null)
    }
  }

  const handleRerunFailedJobs = async (run: WorkflowStatusRun) => {
    if (!canOperateActions) return
    setRerunningRunId(run.run_id)
    try {
      const res = await rerunMutation.mutateAsync(run.run_id)
      message.success(
        <Space size={8}>
          <span>{res.message || `已提交 Run #${run.run_id} 的失败用例重跑`}</span>
          <Link to="/workflow-actions/logs">查看操作日志</Link>
        </Space>,
      )
    } catch (error) {
      const detail = (error as { response?: { data?: { detail?: string } } }).response?.data?.detail
      void queryClient.invalidateQueries({ queryKey: ['workflow-action-logs'] })
      message.error(detail || `Run #${run.run_id} 失败用例重跑提交失败`)
    } finally {
      setRerunningRunId(null)
    }
  }

  const handleDeleteRuns = async (runIds: number[]) => {
    if (!canDelete || runIds.length === 0) return
    try {
      const res = await deleteMutation.mutateAsync(runIds)
      const deletedSet = new Set(runIds)
      setSelectedRunIds((prev) => prev.filter((id) => !deletedSet.has(id)))
      const failureSuffix = res.deleted_failures > 0 ? `（含 ${res.deleted_failures} 条关联失败追踪）` : ''
      message.success(`已标记删除 ${res.deleted_runs} 条记录${failureSuffix}，已从列表及综合报告统计中排除`)
    } catch (error) {
      const detail = (error as { response?: { data?: { detail?: string } } }).response?.data?.detail
      message.error(detail || '删除失败')
    }
  }

  const confirmBatchDelete = () => {
    if (!canDelete || selectedRunIds.length === 0) return
    modal.confirm({
      title: `确定标记删除选中的 ${selectedRunIds.length} 条 Workflow 记录？`,
      content: '标记删除后将从 Workflow 状态、每日失败追踪及综合报告统计中排除（数据库保留原始记录，重新同步不会恢复），可在「已删除」中随时恢复。',
      okText: '标记删除',
      cancelText: '取消',
      okButtonProps: { danger: true },
      onOk: () => handleDeleteRuns(selectedRunIds),
    })
  }

  const handleSelectPreset = (nextPreset: CIDatePreset) => {
    persistDatePreset(nextPreset)
    const todayNow = syncCurrentDay()
    const unchanged = page === 1 && datePreset === nextPreset && todayNow === currentDay
    setPage(1)
    setDatePreset(nextPreset)
    setCustomDateRange([null, null])
    if (unchanged) {
      void refetchActiveView()
    }
  }

  const handleAllDates = () => {
    handleSelectPreset('all')
  }

  const isAllActive = datePreset === 'all'
  const isTodayActive = datePreset === 'today'
  const is7dActive = datePreset === '7d'
  const is30dActive = datePreset === '30d'

  const applyCustomDateRange = (nextStart: Dayjs | null, nextEnd: Dayjs | null) => {
    if (!nextStart && !nextEnd) {
      handleSelectPreset('all')
      return
    }
    const unchanged = page === 1
      && datePreset === 'custom'
      && Boolean(nextStart) === Boolean(customDateRange[0])
      && Boolean(nextEnd) === Boolean(customDateRange[1])
      && (!nextStart || customDateRange[0]?.isSame(nextStart, 'day'))
      && (!nextEnd || customDateRange[1]?.isSame(nextEnd, 'day'))
    setPage(1)
    setDatePreset('custom')
    setCustomDateRange([nextStart, nextEnd])
    if (unchanged) {
      void refetchActiveView()
    }
  }

  const columns = [
    {
      title: 'Run #',
      dataIndex: 'run_id',
      key: 'run_id',
      width: 130,
      className: 'ci-num',
      render: (runId: number, run: WorkflowStatusRun) => (
        run.html_url
          ? <a href={run.html_url} target="_blank" rel="noopener noreferrer">{runId}</a>
          : runId
      ),
    },
    {
      title: 'Workflow',
      dataIndex: 'display_name',
      key: 'display_name',
      ellipsis: true,
      render: (name: string, run: WorkflowStatusRun) => (
        <Tooltip title={name}>
          <span>{name || run.workflow_name}</span>
        </Tooltip>
      ),
    },
    {
      title: '分支',
      dataIndex: 'branch',
      key: 'branch',
      width: 140,
      ellipsis: { showTitle: false },
      render: (branch: string | null | undefined) => (
        branch ? (
          <Tooltip title={branch}>
            <Tag
              color="geekblue"
              style={{
                display: 'inline-block',
                marginInlineEnd: 0,
                maxWidth: '100%',
                overflow: 'hidden',
                textOverflow: 'ellipsis',
                verticalAlign: 'bottom',
              }}
            >
              {branch}
            </Tag>
          </Tooltip>
        ) : '--'
      ),
    },
    {
      title: '分类',
      dataIndex: 'category',
      key: 'category',
      width: 110,
      render: (category: WorkflowStatusCategory) => (
        <Tag color={CATEGORY_COLORS[category] || 'default'}>
          {getWorkflowStatusCategoryLabel(category)}
        </Tag>
      ),
    },
    {
      title: 'PR #',
      dataIndex: 'pr_number',
      key: 'pr_number',
      width: 90,
      className: 'ci-num',
      render: (prNumber: number | null, run: WorkflowStatusRun) => (
        prNumber
          ? run.pr_url
            ? <a href={run.pr_url} target="_blank" rel="noopener noreferrer">#{prNumber}</a>
            : <span>#{prNumber}</span>
          : '--'
      ),
    },
    {
      title: 'Cases (T/S/F/R)',
      dataIndex: 'cases',
      key: 'cases',
      width: 155,
      render: (_: unknown, run: WorkflowStatusRun) => renderCases(run),
    },
    {
      title: 'Status',
      dataIndex: 'status',
      key: 'status',
      width: 110,
      render: (_: string, run: WorkflowStatusRun) => renderStatusTag(run),
    },
    {
      title: 'Conclusion',
      dataIndex: 'conclusion',
      key: 'conclusion',
      width: 120,
      render: (_: string | null, run: WorkflowStatusRun) => renderConclusionTag(run),
    },
    {
      title: 'Created',
      dataIndex: 'created_at',
      key: 'created_at',
      width: 180,
      className: 'ci-num',
      render: (createdAt: string | null, run: WorkflowStatusRun) => (
        <span title={run.duration_seconds != null ? `耗时 ${run.duration_seconds} 秒` : undefined}>
          {createdAt ? formatTimezone(createdAt, 'YYYY-MM-DD HH:mm:ss') : '--'}
        </span>
      ),
    },
    {
      title: '操作',
      key: 'action',
      width: 230,
      render: (_: unknown, run: WorkflowStatusRun) => {
        const isSucceeded = run.status === 'completed' && run.conclusion === 'success'
        const isImageRun = run.category === 'Image'
        const hasFailures = (run.cases?.failure ?? 0) > 0
          || run.conclusion === 'failure'
          || run.conclusion === 'timed_out'
          || run.conclusion === 'cancelled'
        const canRerun = !isImageRun && canOperateActions && run.status === 'completed' && hasFailures
        const rerunDisabledReason = isImageRun
          ? '镜像构建不支持重跑'
          : !canOperateActions
            ? '需要重跑权限和 Actions 专项授权'
            : run.status !== 'completed'
              ? '运行中，暂不可重跑'
              : !hasFailures
                ? '无失败用例'
                : ''
        return (
          <Space size={4}>
            {canSync && <Button
              size="small"
              disabled={isSucceeded}
              loading={refreshingRunId === run.run_id}
              onClick={() => void handleRefreshRun(run)}
            >
              Update
            </Button>}
            {canRerunFailed && (canRerun ? (
              <Popconfirm
                title={`确认重跑 Run #${run.run_id} 的失败用例？`}
                description="将联动 Actions 提交重跑，并在操作日志留痕。"
                okText="确认重跑"
                cancelText="取消"
                onConfirm={() => void handleRerunFailedJobs(run)}
              >
                <Button
                  size="small"
                  icon={<RedoOutlined />}
                  loading={rerunningRunId === run.run_id}
                >
                  重跑失败
                </Button>
              </Popconfirm>
            ) : (
              <Tooltip title={rerunDisabledReason}>
                <span>
                  <Button
                    size="small"
                    icon={<RedoOutlined />}
                    disabled
                  >
                    重跑失败
                  </Button>
                </span>
              </Tooltip>
            ))}
            {canDelete && (
              <Popconfirm
                title={`确定标记删除 Run #${run.run_id}？`}
                description="将从列表、失败追踪及综合报告统计中排除，可在「已删除」中恢复。"
                okText="标记删除"
                cancelText="取消"
                okButtonProps={{ danger: true }}
                onConfirm={() => void handleDeleteRuns([run.run_id])}
              >
                <Button
                  size="small"
                  danger
                  type="text"
                  icon={<DeleteOutlined />}
                  aria-label={`删除 Run #${run.run_id}`}
                />
              </Popconfirm>
            )}
          </Space>
        )
      },
    },
  ]

  return (
    <div className={viewMode === 'list' ? 'ci-board-section ci-viewport-section ws-container-scope ws-stack' : 'ci-board-section ws-container-scope ws-stack'}>
      {modalHolder}

      <section
        className={viewMode === 'list'
          ? 'ws-section-card ws-section-card--flush ci-workflow-shell ci-viewport-table-card'
          : 'ws-section-card ws-section-card--flush ci-workflow-shell ci-workflow-shell--bar-only'}
        aria-label="Workflow 状态控制台"
      >
        <div className="ws-command-bar ci-wf-command-bar">
          <div className="ws-command-bar__start">
            <Segmented
              size="small"
              value={viewMode}
              onChange={(val) => setViewMode(val as WorkflowStatusViewMode)}
              options={[
                { value: 'list', label: '列表视图', icon: <UnorderedListOutlined /> },
                { value: 'branch', label: '分支聚合', icon: <AppstoreOutlined /> },
              ]}
            />
            <span className="ws-command-bar__divider" aria-hidden="true" />
            <DatePicker.RangePicker
              className="ci-date-range-picker"
              aria-label="时间范围"
              size="small"
              value={[dateRange[0], dateRange[1]]}
              placeholder={['开始日期', '结束日期']}
              allowEmpty={[true, true]}
              allowClear
              onChange={(values) => {
                const nextStart = values?.[0] ? values[0].startOf('day') : null
                const nextEnd = values?.[1] ? values[1].endOf('day') : null
                applyCustomDateRange(nextStart, nextEnd)
              }}
            />
            <div className="ci-wf-presets" role="group" aria-label="快捷时间范围">
              <Button
                size="small"
                autoInsertSpace={false}
                className={`ci-date-quick-btn${isTodayActive ? ' is-active' : ''}`}
                aria-pressed={isTodayActive}
                onClick={() => handleSelectPreset('today')}
              >
                今天
              </Button>
              <Button
                size="small"
                autoInsertSpace={false}
                className={`ci-date-quick-btn${is7dActive ? ' is-active' : ''}`}
                aria-pressed={is7dActive}
                onClick={() => handleSelectPreset('7d')}
              >
                近 7 天
              </Button>
              <Button
                size="small"
                autoInsertSpace={false}
                className={`ci-date-quick-btn${is30dActive ? ' is-active' : ''}`}
                aria-pressed={is30dActive}
                onClick={() => handleSelectPreset('30d')}
              >
                近 30 天
              </Button>
              <Button
                size="small"
                autoInsertSpace={false}
                className={`ci-date-quick-btn${isAllActive ? ' is-active' : ''}`}
                aria-pressed={isAllActive}
                onClick={() => handleSelectPreset('all')}
              >
                全部
              </Button>
            </div>
          </div>

          <div className="ws-command-bar__end">
            <div className="ci-auto-refresh-control">
              <Switch size="small" aria-label="自动更新" checked={autoRefresh} onChange={setAutoRefresh} />
              <span className="ci-filter-label">自动更新</span>
              <InputNumber
                aria-label="自动更新间隔（秒）"
                size="small"
                min={5}
                max={6000}
                value={refreshInterval}
                onChange={(value) => {
                  if (typeof value === 'number') {
                    setRefreshInterval(Math.min(6000, Math.max(5, value)))
                  }
                }}
                style={{ width: 64 }}
              />
              <span className="ci-filter-label">秒</span>
            </div>
            {(can('ci.config.read') || canDelete || viewMode === 'branch' || canSync) &&
              <span className="ws-command-bar__divider" aria-hidden="true" />}
            {can('ci.config.read') && <Button size="small" icon={<SettingOutlined />} onClick={() => navigate('/ci/config?tab=rules')}>
              关注配置
            </Button>}
            {canDelete && (
              <Button
                size="small"
                icon={<RestOutlined />}
                onClick={() => setDeletedDrawerOpen(true)}
              >
                已删除
              </Button>
            )}
            {viewMode === 'branch' && (
              <>
                {full && <Button
                  size="small"
                  icon={<HistoryOutlined />}
                  onClick={() => setArchivesOpen(true)}
                >
                  历史归档
                </Button>}
                <Tooltip title="仅从数据库重新读取当前内容">
                  <Button
                    size="small"
                    icon={<ReloadOutlined />}
                    loading={branchCardsQuery.isRefetching && !branchCardsQuery.isPlaceholderData}
                    disabled={branchCardsQuery.isLoading || branchCardsQuery.isPlaceholderData}
                    onClick={() => {
                      const nextDay = syncCurrentDay()
                      if (nextDay === currentDay) {
                        void refetchBranchCards()
                      }
                    }}
                  >
                    刷新
                  </Button>
                </Tooltip>
              </>
            )}
            {canSync && <Tooltip title="立即按配置采集最新 Workflow 数据入库并刷新">
              <Button
                type="primary"
                size="small"
                icon={<CloudSyncOutlined />}
                loading={syncing}
                onClick={() => void handleSyncNow()}
              >
                {syncButtonLabel}
              </Button>
            </Tooltip>}
          </div>
        </div>

        <div className="ci-wf-filter-strip">
          <div className="ci-wf-filter-strip__start">
            <div className="ci-wf-branch-filter">
              <label htmlFor={branchSelectId} className="ci-filter-label">分支筛选</label>
              <Select<string[]>
                id={branchSelectId}
                className="ci-wf-branch-select"
                mode="multiple"
                size="small"
                allowClear
                showSearch
                placeholder="全部分支"
                notFoundContent="暂无可选分支"
                maxTagCount="responsive"
                popupMatchSelectWidth={false}
                value={branches}
                options={branchOptions}
                filterOption={(input, option) =>
                  String(option?.value ?? '').toLowerCase().includes(input.trim().toLowerCase())
                }
                onChange={(nextValues) => {
                  setPage(1)
                  setBranches(normalizeSelectedBranches(nextValues))
                }}
              />
            </div>
            <span className="ws-command-bar__divider" aria-hidden="true" />
            {viewMode === 'list' ? (
              <>
                <span className="ci-filter-label">分类筛选</span>
                <div className="ci-cat-pill-group">
                  {CATEGORY_OPTIONS.map((category) => {
                    const checked = categories.includes(category)
                    return (
                      <label
                        key={category}
                        className={checked ? 'ci-cat-pill ci-cat-pill--active' : 'ci-cat-pill'}
                      >
                        <Checkbox
                          checked={checked}
                          onChange={(event) => {
                            setPage(1)
                            setCategories((previous) => (
                              event.target.checked
                                ? [...previous, category]
                                : previous.filter((item) => item !== category)
                            ))
                          }}
                        >
                          {getWorkflowStatusCategoryLabel(category)}
                        </Checkbox>
                      </label>
                    )
                  })}
                </div>
                <Button
                  size="small"
                  type="text"
                  onClick={() => {
                    setPage(1)
                    setCategories([])
                    setBranches([])
                  }}
                  disabled={categories.length === 0 && branches.length === 0}
                >
                  清空
                </Button>
              </>
            ) : (
              <>
                <span className="ci-filter-label">聚合范围</span>
                <Tag color="blue" style={{ marginInlineEnd: 0 }}>按规则聚合</Tag>
                {branchCardsQuery.data && (
                  <Text type="secondary" className="ci-num" style={{ fontSize: 12 }}>
                    聚合规则 {branchCardsQuery.data.aggregation_rule_count} 条 · 分支 {branchCardsQuery.data.total_branches} 个 · Workflow {branchCardsQuery.data.total_workflows} 个
                  </Text>
                )}
              </>
            )}
          </div>

          <div className="ci-wf-filter-strip__end">
            {!full && <Text type="secondary">仅公开运行</Text>}
            {viewMode === 'list' && runsQuery.data?.filter_enabled && (runsQuery.data?.enabled_rule_count ?? 0) > 0 && (
              <Tag color="blue" style={{ marginInlineEnd: 0 }}>
                已启用规则过滤（{runsQuery.data.enabled_rule_count} 条）
              </Tag>
            )}
            {viewMode === 'list' && canDelete && selectedRunIds.length > 0 && (
              <Space size={6}>
                <Button
                  size="small"
                  type="text"
                  onClick={() => setSelectedRunIds([])}
                >
                  取消选择
                </Button>
                <Button
                  size="small"
                  danger
                  icon={<DeleteOutlined />}
                  disabled={deleteMutation.isPending || runsQuery.isPlaceholderData || !runsQuery.data}
                  loading={deleteMutation.isPending}
                  onClick={confirmBatchDelete}
                >
                  删除 ({selectedRunIds.length})
                </Button>
              </Space>
            )}
          </div>
        </div>

        {viewMode === 'list' && (
          <div className="ci-wf-table-body">
            {runsQuery.isError && (
              <div className="ci-wf-error-pad">
                <QueryFailure
                  subject="Workflow 列表"
                  hasData={!!runsQuery.data}
                  error={runsQuery.error}
                  retrying={runsQuery.isFetching}
                  onRetry={refetchRuns}
                />
              </div>
            )}
            {!(runsQuery.isError && !runsQuery.data) && (
              <div className="ws-table-scroll ci-wf-table-scroll" tabIndex={0}>
                <RefreshLayout
                  refresh={() => {
                    const nextDay = syncCurrentDay()
                    return nextDay === currentDay ? refetchRuns() : undefined
                  }}
                  refreshing={runsQuery.isFetching}
                  initialLoading={runsQuery.isLoading}
                  stale={runsQuery.isPlaceholderData}
                  table={(
                    <Table
                      size="middle"
                      columns={showActions ? columns : columns.filter(column => column.key !== 'action')}
                      dataSource={visibleRuns}
                      rowKey="run_id"
                      rowSelection={canDelete ? {
                        selectedRowKeys: selectedRunIds,
                        preserveSelectedRowKeys: true,
                        onChange: (keys) => setSelectedRunIds(keys.map(Number)),
                      } : undefined}
                      loading={runsQuery.isLoading}
                      pagination={{
                        current: page,
                        pageSize,
                        total: totalRuns,
                        showSizeChanger: true,
                        pageSizeOptions: ['10', '20', '50', '100'],
                        showTotal: (total) => (
                          <span className="daily-table-pagination-total">
                            <RefreshButton disabled={runsQuery.isFetching} />
                            <span>共 {total} 条</span>
                          </span>
                        ),
                        onChange: (nextPage, nextPageSize) => {
                          setPage(nextPageSize === pageSize ? nextPage : 1)
                          setPageSize(nextPageSize)
                        },
                      }}
                      scroll={visibleRuns.length > 0 ? { x: showActions ? 1400 : 1130 } : undefined}
                    />
                  )}
                />
              </div>
            )}
          </div>
        )}
      </section>

      {viewMode === 'branch' && (
        <>
          {branchCardsQuery.isError && (
            <QueryFailure
              subject="分支聚合"
              hasData={!!branchCardsQuery.data}
              error={branchCardsQuery.error}
              retrying={branchCardsQuery.isFetching}
              onRetry={refetchBranchCards}
            />
          )}
          {!(branchCardsQuery.isError && !branchCardsQuery.data) && (
            <WorkflowBranchCardsView
              data={branchCardsQuery.data}
              loading={branchCardsQuery.isLoading || branchCardsQuery.isPlaceholderData}
              canOperateActions={canOperateActions}
              refreshingRunId={refreshingRunId}
              rerunningRunId={rerunningRunId}
              hasDateFilter={Boolean(dateRange[0] || dateRange[1])}
              hasBranchFilter={branches.length > 0}
              onClearDateFilter={handleAllDates}
              onClearBranchFilter={() => {
                setPage(1)
                setBranches([])
              }}
              onRefreshRun={(run) => void handleRefreshRun(run)}
              onRerunFailedJobs={(run) => void handleRerunFailedJobs(run)}
            />
          )}
        </>
      )}

      {full && <WorkflowBranchArchivesDrawer
        open={archivesOpen}
        onClose={() => setArchivesOpen(false)}
      />}

      {canDelete && (
        <WorkflowDeletedDrawer
          open={deletedDrawerOpen}
          onClose={() => setDeletedDrawerOpen(false)}
        />
      )}
    </div>
  )
}
