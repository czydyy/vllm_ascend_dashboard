import { useState } from 'react'
import {
  Button,
  Checkbox,
  Drawer,
  Empty,
  Input,
  Popconfirm,
  Space,
  Table,
  Tag,
  Tooltip,
  Typography,
  message,
} from 'antd'
import { InfoCircleOutlined, ReloadOutlined, RollbackOutlined } from '@ant-design/icons'
import type { ColumnsType } from 'antd/es/table'
import {
  useDeletedWorkflowStatusRuns,
  useRestoreWorkflowStatusRuns,
} from '../hooks/useCI'
import type { WorkflowStatusRun } from '../services/ci'
import { renderConclusionTag } from '../utils/ciRenderers'
import { responseErrorText } from '../utils/requestError'
import { formatTimezone } from '../utils/timezone'
import { QueryFailure } from './QueryFailure'

const { Text } = Typography

interface WorkflowDeletedDrawerProps {
  open: boolean
  onClose: () => void
}

export default function WorkflowDeletedDrawer({ open, onClose }: WorkflowDeletedDrawerProps) {
  const [keyword, setKeyword] = useState('')
  const [submittedKeyword, setSubmittedKeyword] = useState('')
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [selectedRunIds, setSelectedRunIds] = useState<number[]>([])
  const [restoreFailures, setRestoreFailures] = useState(true)

  const query = useDeletedWorkflowStatusRuns(
    { keyword: submittedKeyword || undefined, page, page_size: pageSize },
    open,
  )
  const restoreMutation = useRestoreWorkflowStatusRuns()

  const items = query.data?.items || []
  const total = query.data?.total ?? 0

  const handleRestore = async (runIds: number[]) => {
    if (runIds.length === 0) return
    try {
      const res = await restoreMutation.mutateAsync({ runIds, restoreFailures })
      const restoredSet = new Set(runIds)
      setSelectedRunIds((prev) => prev.filter((id) => !restoredSet.has(id)))
      const failurePart = res.restored_failures > 0
        ? `（同步恢复 ${res.restored_failures} 条关联失败追踪记录）`
        : ''
      message.success(`已恢复 ${res.restored_runs} 条 Workflow 记录${failurePart}`)
    } catch (error) {
      message.error(responseErrorText(error) || '恢复失败')
    }
  }

  const columns: ColumnsType<WorkflowStatusRun> = [
    {
      title: 'Run #',
      dataIndex: 'run_id',
      key: 'run_id',
      width: 132,
      render: (runId: number, record) => (
        record.html_url ? (
          <a href={record.html_url} target="_blank" rel="noopener noreferrer" className="ci-num">
            {runId}
          </a>
        ) : (
          <span className="ci-num">{runId}</span>
        )
      ),
    },
    {
      title: 'Workflow',
      dataIndex: 'display_name',
      key: 'display_name',
      width: 220,
      ellipsis: true,
      render: (val: string, record) => (
        <Text title={val || record.workflow_name}>{val || record.workflow_name}</Text>
      ),
    },
    {
      title: '分支',
      dataIndex: 'branch',
      key: 'branch',
      width: 160,
      ellipsis: true,
      render: (branch: string | null | undefined) => (
        branch ? <Tag style={{ marginInlineEnd: 0 }}>{branch}</Tag> : <Text type="secondary">—</Text>
      ),
    },
    {
      title: '结论',
      dataIndex: 'conclusion',
      key: 'conclusion',
      width: 100,
      render: (conclusion: string | null) => renderConclusionTag(conclusion),
    },
    {
      title: '删除人',
      dataIndex: 'deleted_by',
      key: 'deleted_by',
      width: 110,
      render: (val: string | null | undefined) => val || <Text type="secondary">—</Text>,
    },
    {
      title: '删除时间',
      dataIndex: 'deleted_at',
      key: 'deleted_at',
      width: 168,
      render: (val: string | null | undefined) => (
        val ? <span className="ci-num">{formatTimezone(val, 'YYYY-MM-DD HH:mm:ss')}</span> : <Text type="secondary">—</Text>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 88,
      fixed: 'right',
      render: (_: unknown, record) => (
        <Popconfirm
          title={`确认恢复 Run #${record.run_id}？`}
          description={restoreFailures ? '恢复后将重新参与列表、失败追踪及综合报告统计。' : '仅恢复 Workflow 记录，不自动恢复关联失败记录。'}
          okText="恢复"
          cancelText="取消"
          onConfirm={() => void handleRestore([record.run_id])}
        >
          <Button
            type="link"
            size="small"
            icon={<RollbackOutlined />}
            loading={restoreMutation.isPending}
            style={{ paddingInline: 4 }}
          >
            恢复
          </Button>
        </Popconfirm>
      ),
    },
  ]

  const deletedHint =
    '已标记删除的 Workflow 不会出现在列表、失败追踪及综合报告中，重新同步也不会自动恢复；点击「恢复」可重新纳入展示与统计。'

  return (
    <Drawer
      title={(
        <Space size={4} align="center">
          <span>{`已删除 Workflow（${total}）`}</span>
          <Tooltip
            title={deletedHint}
            trigger={['hover', 'focus', 'click']}
            placement="bottomLeft"
          >
            <button
              type="button"
              className="ws-toolbar-info-trigger"
              aria-label="查看已删除 Workflow 说明"
            >
              <InfoCircleOutlined aria-hidden="true" />
            </button>
          </Tooltip>
        </Space>
      )}
      open={open}
      onClose={onClose}
      width="min(1040px, 92vw)"
      destroyOnHidden={false}
    >
      <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
        <div
          style={{
            display: 'flex',
            flexWrap: 'wrap',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: 8,
          }}
        >
          <Space wrap size={8}>
            <Input.Search
              size="small"
              allowClear
              placeholder="搜索 Run ID / Workflow / 分支 / 删除人"
              value={keyword}
              onChange={(e) => {
                setKeyword(e.target.value)
                if (!e.target.value) {
                  setPage(1)
                  setSubmittedKeyword('')
                }
              }}
              onSearch={(val) => {
                setPage(1)
                setSubmittedKeyword(val.trim())
              }}
              style={{ width: 280 }}
            />
            <Checkbox
              checked={restoreFailures}
              onChange={(e) => setRestoreFailures(e.target.checked)}
            >
              同时恢复随该 Run 删除的失败追踪记录
            </Checkbox>
          </Space>
          <Space size={8}>
            <Button
              size="small"
              icon={<ReloadOutlined />}
              loading={query.isFetching}
              onClick={() => void query.refetch()}
            >
              刷新
            </Button>
            <Popconfirm
              title={`确认恢复选中的 ${selectedRunIds.length} 条 Workflow 记录？`}
              okText="恢复"
              cancelText="取消"
              disabled={selectedRunIds.length === 0}
              onConfirm={() => void handleRestore(selectedRunIds)}
            >
              <Button
                type="primary"
                size="small"
                icon={<RollbackOutlined />}
                disabled={selectedRunIds.length === 0}
                loading={restoreMutation.isPending}
              >
                批量恢复{selectedRunIds.length > 0 ? `（${selectedRunIds.length}）` : ''}
              </Button>
            </Popconfirm>
          </Space>
        </div>

        {query.isError && (
          <QueryFailure
            subject="已删除 Workflow"
            error={query.error}
            hasData={!!query.data}
            retrying={query.isFetching}
            onRetry={query.refetch}
          />
        )}

        <Table<WorkflowStatusRun>
          rowKey="run_id"
          size="small"
          columns={columns}
          dataSource={items}
          loading={query.isLoading}
          locale={{
            emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无已标记删除的 Workflow 记录" />,
          }}
          rowSelection={{
            selectedRowKeys: selectedRunIds,
            onChange: (keys) => setSelectedRunIds(keys.map(Number)),
          }}
          pagination={{
            current: page,
            pageSize,
            total,
            showSizeChanger: true,
            pageSizeOptions: ['10', '20', '50', '100'],
            showTotal: (t) => `共 ${t} 条`,
            onChange: (nextPage, nextSize) => {
              setPage(nextSize === pageSize ? nextPage : 1)
              setPageSize(nextSize)
            },
          }}
          scroll={{ x: 'max-content' }}
        />
      </div>
    </Drawer>
  )
}
