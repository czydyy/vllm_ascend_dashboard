import { Alert, Descriptions, Drawer, Empty, Space, Table, Tag, Typography } from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { useQuery } from '@tanstack/react-query'
import { LoadingState } from '../../components/LoadingFeedback'
import { listRunnerJobs, type RunnerInstance, type RunnerJob } from '../../services/runnerMonitoring'
import {
  ClusterLink,
  formatDuration,
  formatTime,
  RunnerStatusTag,
  TimeText,
} from './shared'

const { Text } = Typography

const jobColumns: ColumnsType<RunnerJob> = [
  {
    title: 'Job',
    dataIndex: 'job_name',
    ellipsis: true,
    render: (value: string, record) => (
      <Space direction="vertical" size={0}>
        <Text>{value || record.workflow_name || '-'}</Text>
        <Text type="secondary">{record.repository || '-'}</Text>
      </Space>
    ),
  },
  {
    title: '状态',
    dataIndex: 'conclusion',
    width: 100,
    render: (conclusion: string | null, record) => (
      <Tag color={conclusion === 'success' ? 'green' : conclusion && conclusion !== 'skipped' ? 'red' : 'default'}>
        {conclusion || record.status || '-'}
      </Tag>
    ),
  },
  {
    title: '耗时',
    dataIndex: 'duration_seconds',
    width: 90,
    align: 'right',
    render: (value: number | null) => <span style={{ fontVariantNumeric: 'tabular-nums' }}>{formatDuration(value)}</span>,
  },
  {
    title: '开始时间',
    dataIndex: 'started_at',
    width: 170,
    render: value => <TimeText value={value} />,
  },
  {
    title: '操作',
    width: 90,
    render: (_, record) => record.job_url
      ? <a href={record.job_url} target="_blank" rel="noreferrer">GitHub</a>
      : '—',
  },
]

export default function RunnerDetailDrawer({
  runner,
  onClose,
}: {
  runner: RunnerInstance | null
  onClose: () => void
}) {
  const { data: jobs = [], isLoading } = useQuery({
    queryKey: ['runner-jobs', runner?.runner_name],
    queryFn: () => listRunnerJobs(runner?.runner_name || ''),
    enabled: Boolean(runner?.runner_name),
    staleTime: 20_000,
  })
  const job = runner?.current_job
  const schedulingText = runner?.scheduling_reason || runner?.pod_reason || runner?.reason || '-'
  const schedulingMessage = runner?.scheduling_message || runner?.pod_message || runner?.message

  return (
    <Drawer
      open={Boolean(runner)}
      onClose={onClose}
      width={820}
      title={runner ? `Runner · ${runner.runner_name}` : 'Runner 详情'}
      destroyOnClose
    >
      {runner && (
        <Space direction="vertical" size="large" style={{ width: '100%' }}>
          {runner.status === 'pending' && (
            <Alert
              type="warning"
              showIcon
              message={`等待调度${runner.pending_seconds ? ` ${formatDuration(runner.pending_seconds)}` : ''}`}
              description={
                schedulingMessage ||
                (runner.node_name
                  ? `已绑定节点 ${runner.node_name}，等待容器就绪`
                  : 'Runner 已创建，尚未分配到节点')
              }
            />
          )}
          {runner.status === 'offline' && (
            <Alert
              type="error"
              showIcon
              message="Runner 已离线"
              description={schedulingMessage || runner.message || '请检查 Pod 状态与 ARC 控制器日志'}
            />
          )}

          <Descriptions column={2} size="small" bordered>
            <Descriptions.Item label="状态"><RunnerStatusTag status={runner.status} /></Descriptions.Item>
            <Descriptions.Item label="ARC 阶段">{runner.phase || '-'}</Descriptions.Item>
            <Descriptions.Item label="资源池">{runner.pool_name || '-'}</Descriptions.Item>
            <Descriptions.Item label="仓库">{runner.repository || '-'}</Descriptions.Item>
            <Descriptions.Item label="集群"><ClusterLink cluster={runner.cluster_name} /></Descriptions.Item>
            <Descriptions.Item label="命名空间">{runner.namespace || '-'}</Descriptions.Item>
            <Descriptions.Item label="调度节点">
              {runner.node_name || <Text type="warning">未分配节点</Text>}
            </Descriptions.Item>
            <Descriptions.Item label="Pod">
              {runner.pod_name || '-'}
              {runner.pod_phase ? ` · ${runner.pod_phase}` : ''}
            </Descriptions.Item>
            <Descriptions.Item label="调度原因" span={2}>
              {schedulingText}
              {schedulingMessage ? `：${schedulingMessage}` : ''}
            </Descriptions.Item>
            <Descriptions.Item label="Pod IP">{runner.pod_ip || '-'}</Descriptions.Item>
            <Descriptions.Item label="Host IP">{runner.host_ip || '-'}</Descriptions.Item>
            <Descriptions.Item label="Pod 启动">{formatTime(runner.pod_started_at)}</Descriptions.Item>
            <Descriptions.Item label="最近观测">{formatTime(runner.observed_at || runner.last_seen_at)}</Descriptions.Item>
            <Descriptions.Item label="创建时间">{formatTime(runner.created_at)}</Descriptions.Item>
            <Descriptions.Item label="调度完成">{formatTime(runner.scheduled_at)}</Descriptions.Item>
            <Descriptions.Item label="Runner 标签" span={2}>
              <Space wrap size={4}>
                {(runner.runner_labels || []).map(label => <Tag key={label}>{label}</Tag>)}
                {!runner.runner_labels?.length && <Text type="secondary">未采集到注册标签</Text>}
              </Space>
            </Descriptions.Item>
            <Descriptions.Item label="当前 Job" span={2}>
              {job ? (
                <Space direction="vertical" size={4}>
                  <Space wrap>
                    <Text strong>{job.repository || runner.repository || '-'}</Text>
                    <Text>{job.job_name || job.workflow_name || '-'}</Text>
                    <Text type="secondary">开始于 {formatTime(job.started_at)}</Text>
                  </Space>
                  <Space wrap>
                    {job.job_url && <a href={job.job_url} target="_blank" rel="noreferrer">GitHub Job</a>}
                    {job.run_url && <a href={job.run_url} target="_blank" rel="noreferrer">GitHub Run</a>}
                  </Space>
                </Space>
              ) : (
                <Text type="secondary">当前没有绑定 Job</Text>
              )}
            </Descriptions.Item>
          </Descriptions>

          <section
            style={{ borderTop: '1px solid var(--hairline, var(--border-subtle))', paddingTop: 16 }}
            aria-label="最近任务"
          >
            <h3 className="ws-section-title" style={{ marginBottom: 12 }}>最近任务</h3>
            {isLoading && jobs.length === 0 ? (
              <LoadingState layout="section" label="正在加载最近任务…" />
            ) : jobs.length === 0 ? (
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无该 Runner 的历史任务" />
            ) : (
              <div className="ws-table-scroll" tabIndex={0} role="region" aria-label="Runner 最近任务">
                <Table<RunnerJob>
                  rowKey="job_id"
                  size="small"
                  dataSource={jobs}
                  columns={jobColumns}
                  scroll={{ x: 700 }}
                  pagination={false}
                />
              </div>
            )}
          </section>
        </Space>
      )}
    </Drawer>
  )
}
