import { Alert, Button, Space, Tag, Tooltip, Typography } from 'antd'
import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { usePermissions } from '../../hooks/usePermissions'
import type { RunnerClusterHealth } from '../../services/runnerMonitoring'

const { Text } = Typography

export const STATUS_META: Record<string, { color: string; label: string }> = {
  idle: { color: 'green', label: '空闲' },
  busy: { color: 'blue', label: '运行中' },
  pending: { color: 'gold', label: '等待调度' },
  offline: { color: 'red', label: '离线' },
  completed: { color: 'default', label: '已结束' },
  unknown: { color: 'default', label: '未知' },
}

export const HEALTH_META: Record<string, { color: string; label: string }> = {
  ok: { color: 'green', label: '正常' },
  partial: { color: 'gold', label: '部分字段缺失' },
  stale: { color: 'orange', label: '使用最近快照' },
  failed: { color: 'red', label: '采集失败' },
}

export const PHASE_META: Record<string, { color: string; label: string }> = {
  queued: { color: 'orange', label: '排队中' },
  in_progress: { color: 'blue', label: '运行中' },
  waiting: { color: 'orange', label: '排队中' },
  pending: { color: 'orange', label: '排队中' },
  completed: { color: 'default', label: '已完成' },
}

export const RunnerStatusTag = ({ status }: { status: string }) => {
  const meta = STATUS_META[status] || STATUS_META.unknown
  return <Tag color={meta.color}>{meta.label}</Tag>
}

export const HealthTag = ({ status }: { status: string }) => {
  const meta = HEALTH_META[status] || { color: 'default', label: status || '未知' }
  return <Tag color={meta.color}>{meta.label}</Tag>
}

export const JobStatusTag = ({ status }: { status?: string | null }) => {
  if (!status) return <Tag>-</Tag>
  const meta = PHASE_META[status] || { color: 'default', label: status }
  return <Tag color={meta.color}>{meta.label}</Tag>
}

export const formatTime = (value?: string | null) => {
  if (!value) return '-'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleString('zh-CN', { hour12: false })
}

export const formatShortTime = (value?: string | null) => {
  if (!value) return '-'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleString('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  })
}

export const formatDuration = (seconds?: number | null) => {
  if (seconds === undefined || seconds === null) return '-'
  if (seconds < 60) return `${Math.max(0, Math.floor(seconds))}s`
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return `${minutes}m ${Math.floor(seconds % 60)}s`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours}h ${minutes % 60}m`
  return `${Math.floor(hours / 24)}d ${hours % 24}h`
}

export const formatRelative = (value?: string | null) => {
  if (!value) return '-'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  const seconds = Math.max(0, Math.floor((Date.now() - date.getTime()) / 1000))
  if (seconds < 60) return `${seconds} 秒前`
  if (seconds < 3600) return `${Math.floor(seconds / 60)} 分钟前`
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} 小时前`
  return `${Math.floor(seconds / 86400)} 天前`
}

export const TimeText = ({
  value,
  relative = false,
}: {
  value?: string | null
  relative?: boolean
}) => (
  <Tooltip title={formatTime(value)}>
    <Text type="secondary" style={{ fontVariantNumeric: 'tabular-nums' }}>
      {relative ? formatRelative(value) : formatTime(value)}
    </Text>
  </Tooltip>
)

export const CollectionNotice = ({
  health,
  onOpenCollection,
}: {
  health: RunnerClusterHealth[]
  onOpenCollection?: () => void
}) => {
  const degraded = health.filter(item => item.status !== 'ok')
  if (!degraded.length) return null
  const stale = health.filter(item => item.status === 'stale')
  const failed = health.filter(item => item.status === 'failed')
  const partial = health.filter(item => item.status === 'partial')
  const lines = degraded.map(item => {
    if (item.status === 'stale') {
      return `${item.cluster_name}：显示 ${formatShortTime(item.last_success_at)} 的快照（${item.instance_count} 个 Runner）`
    }
    if (item.status === 'failed') {
      return `${item.cluster_name}：${item.error || '采集失败'}，暂无历史快照`
    }
    return `${item.cluster_name}：${(item.warnings || []).join('；') || '部分字段缺失'}`
  })
  return (
    <Alert
      type={failed.length ? 'error' : stale.length ? 'warning' : 'info'}
      showIcon
      message={
        failed.length
          ? `${failed.length} 个集群暂未采集到 Runner`
          : stale.length
            ? `${stale.length} 个集群正在使用最近成功快照`
            : `${partial.length} 个集群部分字段采集不完整`
      }
      description={
        <Space direction="vertical" size={2}>
          {lines.map(line => <Text key={line}>{line}</Text>)}
        </Space>
      }
      action={
        onOpenCollection ? (
          <Button size="small" onClick={onOpenCollection}>
            查看采集状态
          </Button>
        ) : undefined
      }
    />
  )
}

export const SectionTitle = ({
  title,
  extra,
}: {
  title: string
  extra?: ReactNode
}) => (
  <div className="ws-section-header">
    <div className="ws-section-header__copy">
      <h2 className="ws-section-title">{title}</h2>
    </div>
    {extra && <div className="ws-section-actions">{extra}</div>}
  </div>
)

export const RunnerLink = ({ repository }: { repository?: string | null }) => {
  if (!repository) return <Text type="secondary">-</Text>
  return (
    <a href={`https://github.com/${repository}`} target="_blank" rel="noreferrer">
      {repository}
    </a>
  )
}

export const ClusterLink = ({ cluster }: { cluster: string }) => {
  const can = usePermissions()
  if (!can('resource.read')) return <>{cluster}</>
  return <Link to={`/runners?tab=inventory&cluster=${encodeURIComponent(cluster)}`}>{cluster}</Link>
}
