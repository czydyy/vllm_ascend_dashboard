import { useState } from 'react'
import {
  Alert,
  Button,
  Input,
  Select,
  Space,
  Statistic,
  Table,
  Tag,
  Tooltip,
  Typography,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { ReloadOutlined, SearchOutlined } from '@ant-design/icons'
import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { LoadingState, RefreshProgress } from '../../components/LoadingFeedback'
import {
  listRunnerInstances,
  type RunnerCurrentJob,
  type RunnerInstance,
  type RunnerInstanceFilters,
} from '../../services/runnerMonitoring'
import RunnerDetailDrawer from './RunnerDetailDrawer'
import {
  ClusterLink,
  CollectionNotice,
  formatDuration,
  RunnerLink,
  RunnerStatusTag,
  TimeText,
} from './shared'

const { Text } = Typography

const STATUS_OPTIONS = [
  { value: 'busy', label: '运行中' },
  { value: 'idle', label: '空闲' },
  { value: 'pending', label: '等待调度' },
  { value: 'offline', label: '离线' },
  { value: 'completed', label: '已结束' },
  { value: 'unknown', label: '未知' },
]

const runningSeconds = (startedAt?: string | null) => {
  if (!startedAt) return null
  const started = new Date(startedAt).getTime()
  if (Number.isNaN(started)) return null
  return Math.max(Math.floor((Date.now() - started) / 1000), 0)
}

const JobCell = ({ job }: { job: RunnerCurrentJob }) => (
  <Space direction="vertical" size={1}>
    <Tooltip title={job.job_name || job.workflow_name || '未命名 Job'}>
      <Text
        strong
        style={{
          display: 'block',
          maxWidth: 280,
          overflow: 'hidden',
          textOverflow: 'ellipsis',
          whiteSpace: 'nowrap',
        }}
      >
        {job.job_name || job.workflow_name || '未命名 Job'}
      </Text>
    </Tooltip>
    {job.repository && (
      <Tooltip title={job.repository}>
        <Text
          type="secondary"
          style={{
            display: 'block',
            maxWidth: 280,
            overflow: 'hidden',
            textOverflow: 'ellipsis',
            whiteSpace: 'nowrap',
          }}
        >
          {job.repository}
        </Text>
      </Tooltip>
    )}
    <Space wrap size={8}>
      <Text type="secondary" style={{ fontVariantNumeric: 'tabular-nums' }}>
        已运行 {formatDuration(runningSeconds(job.started_at))}
      </Text>
      {job.job_url && <a href={job.job_url} target="_blank" rel="noreferrer">GitHub Job</a>}
    </Space>
  </Space>
)

export default function InstancesTab({
  active,
  initialFilters,
  onOpenCollection,
}: {
  active: boolean
  initialFilters: RunnerInstanceFilters
  onOpenCollection: () => void
}) {
  const [filters, setFilters] = useState<RunnerInstanceFilters>(initialFilters)
  const [clusterInput, setClusterInput] = useState(initialFilters.cluster || '')
  const [repoInput, setRepoInput] = useState(initialFilters.repository || '')
  const [labelInput, setLabelInput] = useState(initialFilters.label || '')
  const [keywordInput, setKeywordInput] = useState(initialFilters.q || '')
  const [selected, setSelected] = useState<RunnerInstance | null>(null)

  const { data, isLoading, isFetching, isPlaceholderData, error, refetch } = useQuery({
    queryKey: ['runner-instances', filters],
    queryFn: () => listRunnerInstances(filters),
    refetchInterval: active ? 20_000 : false,
    placeholderData: keepPreviousData,
  })
  const instances = data?.instances || []
  const totals = data?.totals || {}

  const updateFilter = (key: keyof RunnerInstanceFilters, value?: string) => {
    setFilters(prev => ({ ...prev, [key]: value || undefined }))
  }

  const columns: ColumnsType<RunnerInstance> = [
    {
      title: 'Runner',
      key: 'runner',
      width: 190,
      fixed: 'left',
      render: (_, record) => (
        <Space direction="vertical" size={0}>
          <Text strong>{record.runner_name}</Text>
          <Text type="secondary" style={{ fontSize: 12 }}>{record.runner_resource_name || record.runner_id}</Text>
        </Space>
      ),
    },
    {
      title: '状态',
      dataIndex: 'status',
      width: 84,
      render: (status: string, record) => (
        <Tooltip title={record.message || record.reason || ''}>
          <span><RunnerStatusTag status={status} /></span>
        </Tooltip>
      ),
    },
    {
      title: '调度位置',
      key: 'placement',
      width: 230,
      render: (_, record) => (
        <Space direction="vertical" size={0}>
          {record.node_name ? (
            <Space size={4}>
              <Text strong>{record.node_name}</Text>
              {record.status === 'pending' && <Tag color="gold">等待容器就绪</Tag>}
            </Space>
          ) : record.status === 'pending' ? (
            <Text style={{ color: 'var(--status-warning)' }}>尚未分配节点</Text>
          ) : (
            <Text type="secondary">节点未知</Text>
          )}
          <Space size={4} wrap>
            <ClusterLink cluster={record.cluster_name} />
            <Text type="secondary">/ {record.namespace || '-'}</Text>
          </Space>
          <Text type="secondary" style={{ fontSize: 12 }}>
            Pod {record.pod_name || '-'}{record.pod_phase ? ` · ${record.pod_phase}` : ''}
          </Text>
          {(record.scheduling_reason || record.scheduling_message) && (
            <Tooltip title={record.scheduling_message || record.scheduling_reason}>
              <Text type="secondary" ellipsis style={{ fontSize: 12, maxWidth: 240 }}>
                {record.scheduling_reason || record.scheduling_message}
              </Text>
            </Tooltip>
          )}
        </Space>
      ),
    },
    {
      title: '资源池 / 仓库',
      key: 'pool',
      width: 230,
      render: (_, record) => (
        <Space direction="vertical" size={1}>
          <Text>{record.pool_name || '未标注资源池'}</Text>
          <RunnerLink repository={record.repository} />
          {record.runner_group && <Text type="secondary">Runner Group：{record.runner_group}</Text>}
        </Space>
      ),
    },
    {
      title: 'Runs-on 标签',
      dataIndex: 'runner_labels',
      width: 190,
      render: (labels: string[]) => (
        <Space wrap size={2}>
          {(labels || []).slice(0, 3).map(label => <Tag key={label}>{label}</Tag>)}
          {(labels || []).length > 3 && (
            <Tooltip title={(labels || []).join('\n')}>
              <Tag>+{(labels || []).length - 3}</Tag>
            </Tooltip>
          )}
          {!(labels || []).length && <Text type="secondary">-</Text>}
        </Space>
      ),
    },
    {
      title: '当前任务 / 排队',
      key: 'job',
      width: 300,
      render: (_, record) => {
        if (record.current_job) return <JobCell job={record.current_job} />
        if (record.status === 'pending') {
          return (
            <Space direction="vertical" size={1}>
              <Text style={{ color: 'var(--status-warning)' }}>等待节点调度</Text>
              <Text type="secondary">
                已等待 {formatDuration(record.pending_seconds)}
              </Text>
              {(record.scheduling_message || record.pod_message) && (
                <Tooltip title={record.scheduling_message || record.pod_message}>
                  <Text type="secondary" ellipsis style={{ maxWidth: 300, fontSize: 12 }}>
                    {record.scheduling_reason || record.pod_reason || record.scheduling_message}
                  </Text>
                </Tooltip>
              )}
            </Space>
          )
        }
        if (record.status === 'idle') {
          return <Text type="secondary">已就绪，等待领取 Job</Text>
        }
        if (record.status === 'completed') {
          return <Text type="secondary">任务完成，等待回收</Text>
        }
        if (record.status === 'offline') {
          return (
            <Space direction="vertical" size={1}>
              <Text type="danger">运行异常或已离线</Text>
              <Tooltip title={record.message || record.pod_message || record.reason}>
                <Text type="secondary" ellipsis style={{ maxWidth: 300, fontSize: 12 }}>
                  {record.reason || record.pod_reason || record.message || '无更多信息'}
                </Text>
              </Tooltip>
            </Space>
          )
        }
        return <Text type="secondary">-</Text>
      },
    },
    {
      title: '最近观测',
      dataIndex: 'observed_at',
      width: 100,
      render: value => <TimeText value={value} relative />,
    },
  ]

  return (
    <div className="ws-stack">
      <section className="ws-kpi-band ws-kpi-band--cols-6" aria-label="Runner 实例统计">
        <Statistic title="活跃 Runner" loading={isLoading && !data} value={totals.active || 0} />
        <Statistic title="运行中" loading={isLoading && !data} value={totals.busy || 0} valueStyle={{ color: 'var(--info-text, var(--brand-text, var(--brand-700)))' }} />
        <Statistic title="空闲" loading={isLoading && !data} value={totals.idle || 0} valueStyle={{ color: 'var(--status-success)' }} />
        <Statistic title="等待调度" loading={isLoading && !data} value={totals.pending || 0} valueStyle={{ color: 'var(--status-warning)' }} />
        <Statistic title="离线" loading={isLoading && !data} value={totals.offline || 0} valueStyle={{ color: 'var(--status-danger)' }} />
        <Statistic title="已结束" loading={isLoading && !data} value={totals.completed || 0} />
      </section>

      <CollectionNotice health={data?.cluster_health || []} onOpenCollection={onOpenCollection} />

      <section className="ws-command-bar ws-command-bar--subtle" aria-label="Runner 实例筛选工具栏">
        <div className="ws-command-bar__start">
          <Select
            allowClear
            placeholder="状态"
            style={{ width: 120 }}
            value={filters.status}
            onChange={value => updateFilter('status', value)}
            options={STATUS_OPTIONS}
          />
          <Input.Search
            allowClear
            placeholder="集群"
            style={{ width: 150 }}
            value={clusterInput}
            onChange={event => {
              setClusterInput(event.target.value)
              if (!event.target.value.trim()) updateFilter('cluster')
            }}
            onSearch={value => {
              setClusterInput(value.trim())
              updateFilter('cluster', value.trim())
            }}
          />
          <Input.Search
            allowClear
            placeholder="仓库"
            style={{ width: 210 }}
            value={repoInput}
            onChange={event => {
              setRepoInput(event.target.value)
              if (!event.target.value.trim()) updateFilter('repository')
            }}
            onSearch={value => {
              setRepoInput(value.trim())
              updateFilter('repository', value.trim())
            }}
          />
          <Input.Search
            allowClear
            placeholder="标签"
            style={{ width: 170 }}
            value={labelInput}
            onChange={event => {
              setLabelInput(event.target.value)
              if (!event.target.value.trim()) updateFilter('label')
            }}
            onSearch={value => {
              setLabelInput(value.trim())
              updateFilter('label', value.trim())
            }}
          />
          <Input
            allowClear
            prefix={<SearchOutlined />}
            placeholder="Runner / 节点 / Job 关键字"
            style={{ width: 240 }}
            value={keywordInput}
            onChange={event => {
              setKeywordInput(event.target.value)
              if (!event.target.value.trim()) updateFilter('q')
            }}
            onPressEnter={() => updateFilter('q', keywordInput.trim())}
          />
          {Object.values(filters).some(Boolean) && (
            <Button
              onClick={() => {
                setClusterInput('')
                setRepoInput('')
                setLabelInput('')
                setKeywordInput('')
                setFilters({})
              }}
            >
              重置筛选
            </Button>
          )}
        </div>
        <div className="ws-command-bar__end">
          <Button icon={<ReloadOutlined />} loading={isFetching} onClick={() => refetch()}>
            刷新
          </Button>
        </div>
      </section>

      <section
        className="ws-section-card ws-section-card--flush"
        style={{ position: 'relative' }}
        aria-label="Runner 实例列表卡片"
        aria-busy={isFetching}
      >
        {isFetching && !isLoading && <RefreshProgress label="正在刷新 Runner 实例" />}
        <div className="ws-section-header">
          <div className="ws-section-header__copy">
            <h2 className="ws-section-title">Runner 实例</h2>
          </div>
          <div className="ws-section-actions">
            <Text type="secondary" style={{ fontVariantNumeric: 'tabular-nums' }}>
              共 {instances.length} 个
            </Text>
          </div>
        </div>
        <div className="ws-section-body">
          {error ? (
            <div style={{ padding: 16 }}>
              <Alert type="error" showIcon message="Runner 数据加载失败" description={(error as Error).message} />
            </div>
          ) : isLoading && !data ? (
            <LoadingState layout="section" label="正在加载 Runner 实例…" />
          ) : (
            <div className={`ws-table-scroll${isPlaceholderData ? ' ws-stale' : ''}`} tabIndex={0} role="region" aria-label="Runner 实例列表">
              <Table<RunnerInstance>
                rowKey="runner_id"
                size="small"
                dataSource={instances}
                columns={columns}
                scroll={instances.length > 0 ? { x: 1360 } : undefined}
                pagination={{ pageSize: 20, showSizeChanger: true, style: { paddingInline: 16, marginBlock: 12 } }}
                locale={{ emptyText: '当前筛选条件下没有 Runner' }}
                onRow={record => ({
                  onClick: event => {
                    if ((event.target as HTMLElement).closest('a')) return
                    setSelected(record)
                  },
                  style: { cursor: 'pointer' },
                })}
              />
            </div>
          )}
        </div>
      </section>

      <RunnerDetailDrawer runner={selected} onClose={() => setSelected(null)} />
    </div>
  )
}
