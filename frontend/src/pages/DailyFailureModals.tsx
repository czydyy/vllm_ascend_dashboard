import { useState } from 'react'
import {
  Button,
  Checkbox,
  Col,
  DatePicker,
  Drawer,
  Empty,
  Input,
  Modal,
  Popconfirm,
  Radio,
  Row,
  Select,
  Space,
  Table,
  Tag,
  Tooltip,
  Typography,
  message as antdMessage,
} from 'antd'
import {
  DeleteOutlined,
  DownloadOutlined,
  EditOutlined,
  PlusOutlined,
  ReloadOutlined,
  RollbackOutlined,
} from '@ant-design/icons'
import type { ColumnsType } from 'antd/es/table'
import type { Dayjs } from 'dayjs'
import { QueryFailure } from '../components/QueryFailure'
import { useDeletedDailyFailures, useRestoreDailyFailures } from '../hooks/useCI'
import type { DailyFailureJob } from '../services/ci'
import { responseErrorText } from '../utils/requestError'
import { formatTimezone } from '../utils/timezone'
import { STATUS_CONFIG } from './DailyFailureColumns'
import {
  EXPORT_COLUMNS,
  PROBLEM_CATEGORIES,
  resolveBranch,
  resolveModelName,
  type ExportColumnFilter,
} from './dailyFailureHelpers'

const { Text } = Typography
const { TextArea } = Input

export function DailyFailureExportModal({
  open,
  failure,
  onCancel,
  isFullFetching,
  isExportAnalysesFetching,
  exportMatchedCount,
  exportColumns,
  reuseTableColumns,
  onToggleReuse,
  onConfirm,
  exportScope,
  onChangeScope,
  selectedCount,
  allJobsCount,
  exportFilters,
  setExportFilters,
  exportColumnValueOptions,
  onAddFilter,
  updateExportColumnsManual,
}: {
  open: boolean
  failure: React.ReactNode
  onCancel: () => void
  isFullFetching: boolean
  isExportAnalysesFetching: boolean
  exportMatchedCount: number
  exportColumns: string[]
  reuseTableColumns: boolean
  onToggleReuse: (checked: boolean) => void
  onConfirm: () => void
  exportScope: 'selected' | 'all'
  onChangeScope: (scope: 'selected' | 'all') => void
  selectedCount: number
  allJobsCount: number
  exportFilters: ExportColumnFilter[]
  setExportFilters: React.Dispatch<React.SetStateAction<ExportColumnFilter[]>>
  exportColumnValueOptions: Map<string, string[]>
  onAddFilter: () => void
  updateExportColumnsManual: (next: string[]) => void
}) {
  const isLoading = isFullFetching || isExportAnalysesFetching
  return (
    <Modal
      title={(
        <Space wrap>
          <DownloadOutlined />
          <span>导出 Excel</span>
          <Text type="secondary" style={{ fontSize: 13, fontWeight: 400 }}>
            {failure ? null : isLoading ? '正在加载导出数据...' : `将导出 ${exportMatchedCount} 条 / ${exportColumns.length} 列`}
          </Text>
        </Space>
      )}
      open={open}
      onCancel={onCancel}
      width={640}
      footer={(
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 12, alignItems: 'center', justifyContent: 'space-between' }}>
          <Checkbox checked={reuseTableColumns} onChange={(e) => onToggleReuse(e.target.checked)}>
            复用列设置
          </Checkbox>
          <Space size={8}>
            <Button onClick={onCancel}>取消</Button>
            <Button type="primary" loading={isLoading} disabled={isLoading || !!failure || !exportMatchedCount || !exportColumns.length} onClick={onConfirm}>
              {failure ? '确认导出' : isLoading ? '加载中...' : `确认导出（${exportMatchedCount} 条）`}
            </Button>
          </Space>
        </div>
      )}
    >
      {failure}
      <Space direction="vertical" size={16} style={{ width: '100%' }}>
        <div>
          <Text strong style={{ display: 'block', marginBottom: 8 }}>导出范围</Text>
          <Radio.Group
            value={exportScope}
            onChange={(e) => onChangeScope(e.target.value as 'selected' | 'all')}
            style={{ width: '100%' }}
          >
            <Space direction="vertical" size={8} style={{ width: '100%' }}>
              <Radio value="selected" disabled={selectedCount === 0}>
                仅导出已勾选记录（{selectedCount} 条）
              </Radio>
              <Radio value="all">
                导出当前筛选的全部记录（{isFullFetching ? '加载中...' : `${allJobsCount} 条`}）
              </Radio>
            </Space>
          </Radio.Group>
        </div>
        <div>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
            <Text strong>按列匹配筛选行（可选，多条件同时满足）</Text>
            <Space size={8}>
              {exportFilters.length > 0 && (
                <Button type="link" size="small" style={{ padding: 0 }} onClick={() => setExportFilters([])}>
                  清空条件
                </Button>
              )}
              <Button size="small" icon={<PlusOutlined />} onClick={onAddFilter}>
                添加列条件
              </Button>
            </Space>
          </div>
          {exportFilters.length > 0 && (
            <Space direction="vertical" size={8} style={{ width: '100%' }}>
              {exportFilters.map(filter => {
                const options = (exportColumnValueOptions.get(filter.columnKey) || []).map(v => ({ label: v, value: v }))
                return (
                  <div key={filter.id} style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                    <Select
                      size="small"
                      value={filter.columnKey}
                      style={{ width: 150, flexShrink: 0 }}
                      options={EXPORT_COLUMNS.map(col => ({ label: col.label, value: col.key }))}
                      onChange={(nextKey) => {
                        setExportFilters(prev => prev.map(item => (
                          item.id === filter.id ? { ...item, columnKey: nextKey, values: [] } : item
                        )))
                      }}
                    />
                    <Select
                      size="small"
                      mode="tags"
                      allowClear
                      showSearch
                      placeholder="选择或输入匹配值（支持多选/关键词）"
                      style={{ flex: 1, minWidth: 0 }}
                      value={filter.values}
                      options={options}
                      onChange={(nextValues) => {
                        setExportFilters(prev => prev.map(item => (
                          item.id === filter.id ? { ...item, values: nextValues } : item
                        )))
                      }}
                    />
                    <Button
                      size="small"
                      type="text"
                      danger
                      icon={<DeleteOutlined />}
                      onClick={() => setExportFilters(prev => prev.filter(item => item.id !== filter.id))}
                    />
                  </div>
                )
              })}
            </Space>
          )}
        </div>
        <div>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
            <Text strong>导出列（已选 {exportColumns.length} / {EXPORT_COLUMNS.length}）</Text>
            <Space size={8}>
              <Button type="link" size="small" style={{ padding: 0 }} onClick={() => updateExportColumnsManual(EXPORT_COLUMNS.map(c => c.key))}>
                全选
              </Button>
              <Button type="link" size="small" style={{ padding: 0 }} onClick={() => updateExportColumnsManual([])}>
                清空
              </Button>
            </Space>
          </div>
          <Checkbox.Group
            value={exportColumns}
            onChange={(values) => updateExportColumnsManual(values as string[])}
            style={{ width: '100%' }}
          >
            <Row gutter={[8, 8]}>
              {EXPORT_COLUMNS.map(col => (
                <Col span={8} key={col.key}>
                  <Checkbox value={col.key}>{col.label}</Checkbox>
                </Col>
              ))}
            </Row>
          </Checkbox.Group>
        </div>
      </Space>
    </Modal>
  )
}

export function DailyFailureBatchEditModal({
  open,
  selectedCount,
  confirmLoading,
  onOk,
  onCancel,
  canAssign,
  batchOwner,
  setBatchOwner,
  batchProcessingTime,
  setBatchProcessingTime,
  batchClosureTime,
  setBatchClosureTime,
  batchStatus,
  setBatchStatus,
  batchProblemCategory,
  setBatchProblemCategory,
  batchIsCiIssue,
  setBatchIsCiIssue,
  batchRelatedPr,
  setBatchRelatedPr,
  batchNotes,
  setBatchNotes,
}: {
  open: boolean
  selectedCount: number
  confirmLoading: boolean
  onOk: () => void
  onCancel: () => void
  canAssign: boolean
  batchOwner: string | undefined
  setBatchOwner: (v: string | undefined) => void
  batchProcessingTime: Dayjs | null | undefined
  setBatchProcessingTime: (v: Dayjs | null | undefined) => void
  batchClosureTime: Dayjs | null | undefined
  setBatchClosureTime: (v: Dayjs | null | undefined) => void
  batchStatus: string | undefined
  setBatchStatus: (v: string | undefined) => void
  batchProblemCategory: string[] | undefined
  setBatchProblemCategory: (v: string[] | undefined) => void
  batchIsCiIssue: 'yes' | 'no' | 'clear' | undefined
  setBatchIsCiIssue: (v: 'yes' | 'no' | 'clear' | undefined) => void
  batchRelatedPr: string | undefined
  setBatchRelatedPr: (v: string | undefined) => void
  batchNotes: string | undefined
  setBatchNotes: (v: string | undefined) => void
}) {
  return (
    <Modal
      title={<Space><EditOutlined /><span>批量更新（{selectedCount} 条）</span></Space>}
      open={open}
      onOk={onOk}
      onCancel={onCancel}
      confirmLoading={confirmLoading}
      okText="保存"
      cancelText="取消"
      width={480}
    >
      <Text type="secondary">只更新填写的字段，未填写的字段保持原值。</Text>
      <Space direction="vertical" size={16} style={{ width: '100%', marginTop: 16 }}>
        {canAssign && <div>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
            <Text type="secondary">责任人：</Text>
            <Space size={4}>
              <Button type="link" size="small" onClick={() => setBatchOwner(undefined)}>
                不修改
              </Button>
              <Button type="link" size="small" onClick={() => setBatchOwner('')}>
                清空责任人
              </Button>
            </Space>
          </div>
          <Input
            value={batchOwner ?? ''}
            onChange={(event) => setBatchOwner(event.target.value)}
            allowClear
            placeholder="不修改；输入责任人账号"
            style={{ marginTop: 4 }}
          />
          {batchOwner !== undefined && (
            <Text type="secondary" style={{ display: 'block', marginTop: 4, fontSize: 12 }}>
              {batchOwner.trim() ? `将责任人更新为 ${batchOwner.trim()}` : '将清空责任人'}
            </Text>
          )}
        </div>}
        <div>
          <Text type="secondary">处理时间：</Text>
          <DatePicker
            value={batchProcessingTime}
            onChange={setBatchProcessingTime}
            showTime
            allowClear
            placeholder="不修改"
            format="YYYY-MM-DD HH:mm:ss"
            style={{ width: '100%', marginTop: 4 }}
          />
        </div>
        <div>
          <Text type="secondary">闭环时间：</Text>
          <DatePicker
            value={batchClosureTime}
            onChange={setBatchClosureTime}
            showTime
            allowClear
            placeholder="不修改"
            format="YYYY-MM-DD HH:mm:ss"
            style={{ width: '100%', marginTop: 4 }}
          />
        </div>
        <div>
          <Text type="secondary">处理状态：</Text>
          <Select
            value={batchStatus}
            onChange={setBatchStatus}
            allowClear
            placeholder="不修改"
            style={{ width: '100%', marginTop: 4 }}
            options={Object.entries(STATUS_CONFIG).map(([value, config]) => ({
              label: <Space>{config.icon}<span>{config.label}</span></Space>,
              value,
            }))}
          />
        </div>
        <div>
          <Text type="secondary">实际问题分类（可多选）：</Text>
          <Select
            mode="multiple"
            value={batchProblemCategory}
            onChange={(vals) => setBatchProblemCategory(vals.length > 0 ? vals : undefined)}
            allowClear
            placeholder="不修改"
            style={{ width: '100%', marginTop: 4 }}
            options={PROBLEM_CATEGORIES.map(category => ({ label: category, value: category }))}
          />
        </div>
        <div>
          <Text type="secondary">是否为 CI 问题导致失败：</Text>
          <Select
            value={batchIsCiIssue}
            onChange={setBatchIsCiIssue}
            allowClear
            placeholder="不修改"
            style={{ width: '100%', marginTop: 4 }}
            options={[
              { label: <Tag color="orange" style={{ marginInlineEnd: 0 }}>是</Tag>, value: 'yes' },
              { label: <Tag color="blue" style={{ marginInlineEnd: 0 }}>否</Tag>, value: 'no' },
              { label: '清空标记', value: 'clear' },
            ]}
          />
        </div>
        <div>
          <Text type="secondary">关联 PR：</Text>
          <Input
            value={batchRelatedPr}
            onChange={(event) => setBatchRelatedPr(event.target.value)}
            placeholder="不修改；填写如 1234"
            style={{ marginTop: 4 }}
          />
        </div>
        <div>
          <Text type="secondary">备注：</Text>
          <TextArea
            value={batchNotes}
            onChange={(event) => setBatchNotes(event.target.value)}
            placeholder="不修改"
            rows={4}
            style={{ marginTop: 4 }}
          />
        </div>
      </Space>
    </Modal>
  )
}

export function DailyFailureSingleEditModal({
  editingJob,
  confirmLoading,
  onOk,
  onCancel,
  editProcessingTime,
  setEditProcessingTime,
  editClosureTime,
  setEditClosureTime,
  canAssign,
  editOwner,
  setEditOwner,
  editStatus,
  setEditStatus,
  editProblemCategory,
  setEditProblemCategory,
  editIsCiIssue,
  setEditIsCiIssue,
  editRelatedPr,
  setEditRelatedPr,
  editNotes,
  setEditNotes,
}: {
  editingJob: DailyFailureJob | null
  confirmLoading: boolean
  onOk: () => void
  onCancel: () => void
  editProcessingTime: Dayjs | null
  setEditProcessingTime: (v: Dayjs | null) => void
  editClosureTime: Dayjs | null
  setEditClosureTime: (v: Dayjs | null) => void
  canAssign: boolean
  editOwner: string
  setEditOwner: (v: string) => void
  editStatus: string
  setEditStatus: (v: string) => void
  editProblemCategory: string[]
  setEditProblemCategory: (v: string[]) => void
  editIsCiIssue: 'yes' | 'no' | undefined
  setEditIsCiIssue: (v: 'yes' | 'no' | undefined) => void
  editRelatedPr: string
  setEditRelatedPr: (v: string) => void
  editNotes: string
  setEditNotes: (v: string) => void
}) {
  return (
    <Modal
      title={<Space><EditOutlined /><span>更新失败记录</span></Space>}
      centered
      open={!!editingJob}
      onOk={onOk}
      onCancel={onCancel}
      confirmLoading={confirmLoading}
      okText="保存"
      cancelText="取消"
      width={540}
    >
      {editingJob && (
        <Space direction="vertical" size={12} style={{ width: '100%', overflowWrap: 'anywhere' }}>
          <div>
            <Text strong>{editingJob.workflow_name}</Text>
            <Text type="secondary"> / </Text>
            <Text>{editingJob.job_name}</Text>
            {editingJob.display_name && (
              <div><Text style={{ fontSize: 12, color: 'var(--brand-text, var(--brand-700))' }}>{editingJob.display_name}</Text></div>
            )}
          </div>
          {canAssign && <div>
            <Text type="secondary">责任人：</Text>
            <Input
              value={editOwner}
              onChange={(event) => setEditOwner(event.target.value)}
              allowClear
              placeholder="输入责任人账号；留空表示清除"
              style={{ marginTop: 4 }}
            />
          </div>}
          <div>
            <Text type="secondary">失败时间：</Text>
            <Text>{editingJob.started_at ? formatTimezone(editingJob.started_at, 'YYYY-MM-DD HH:mm:ss') : '-'}</Text>
            {editingJob.updated_by && (
              <div>
                <Text type="secondary">上次更新：</Text>
                <Text>{editingJob.updated_by}{editingJob.status_updated_at && ` · ${formatTimezone(editingJob.status_updated_at, 'YYYY-MM-DD HH:mm:ss')}`}</Text>
              </div>
            )}
          </div>
          <div>
            <Text type="secondary">处理状态：</Text>
            <Select
              value={editStatus}
              onChange={setEditStatus}
              style={{ width: '100%', marginTop: 4 }}
              options={Object.entries(STATUS_CONFIG).map(([value, config]) => ({
                label: <Space>{config.icon}<span>{config.label}</span></Space>,
                value,
              }))}
            />
          </div>
          <div>
            <Text type="secondary">问题分类（可多选）：</Text>
            <Select
              mode="multiple"
              value={editProblemCategory}
              onChange={(v) => setEditProblemCategory(v)}
              placeholder="选择问题分类"
              allowClear
              style={{ width: '100%', marginTop: 4 }}
              options={PROBLEM_CATEGORIES.map(c => ({ label: c, value: c }))}
            />
          </div>
          <div>
            <Text type="secondary">是否为 CI 问题导致失败：</Text>
            <Select
              value={editIsCiIssue}
              onChange={setEditIsCiIssue}
              placeholder="未标记"
              allowClear
              style={{ width: '100%', marginTop: 4 }}
              options={[
                { label: <Tag color="orange" style={{ marginInlineEnd: 0 }}>是</Tag>, value: 'yes' },
                { label: <Tag color="blue" style={{ marginInlineEnd: 0 }}>否</Tag>, value: 'no' },
              ]}
            />
          </div>
          <div>
            <Text type="secondary">关联 PR{editProblemCategory.includes('代码问题') || editProblemCategory.includes('开发代码') ? ' (建议填写)' : ''}：</Text>
            <Input
              value={editRelatedPr}
              onChange={(e) => setEditRelatedPr(e.target.value)}
              placeholder="如 1234"
              style={{ marginTop: 4 }}
            />
          </div>
          <div>
            <Text type="secondary">备注：</Text>
            <TextArea
              value={editNotes}
              onChange={(e) => setEditNotes(e.target.value)}
              placeholder="输入处理备注..."
              rows={4}
              style={{ marginTop: 4 }}
            />
          </div>
          <Row gutter={[12, 12]}>
            <Col xs={24} sm={12}>
              <Text type="secondary">处理时间：</Text>
              <DatePicker
                value={editProcessingTime}
                onChange={setEditProcessingTime}
                showTime
                allowClear
                format="YYYY-MM-DD HH:mm:ss"
                style={{ width: '100%', marginTop: 4 }}
              />
            </Col>
            <Col xs={24} sm={12}>
              <Text type="secondary">闭环时间：</Text>
              <DatePicker
                value={editClosureTime}
                onChange={setEditClosureTime}
                showTime
                allowClear
                format="YYYY-MM-DD HH:mm:ss"
                style={{ width: '100%', marginTop: 4 }}
              />
            </Col>
          </Row>
        </Space>
      )}
    </Modal>
  )
}

export function DailyFailureDeletedDrawer({
  open,
  onClose,
}: {
  open: boolean
  onClose: () => void
}) {
  const [message, messageContext] = antdMessage.useMessage()
  const [keyword, setKeyword] = useState('')
  const [submittedKeyword, setSubmittedKeyword] = useState('')
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [selectedIds, setSelectedIds] = useState<number[]>([])

  const query = useDeletedDailyFailures(
    { keyword: submittedKeyword || undefined, page, page_size: pageSize },
    open,
  )
  const restoreMutation = useRestoreDailyFailures()

  const items = query.data?.items || []
  const total = query.data?.total ?? 0

  const handleRestore = async (ids: number[]) => {
    if (ids.length === 0) return
    try {
      const res = await restoreMutation.mutateAsync(ids)
      const restoredSet = new Set(ids)
      setSelectedIds((prev) => prev.filter((id) => !restoredSet.has(id)))
      if (res.skipped_deleted_run > 0 && res.restored === 0) {
        message.warning(res.message)
      } else if (res.skipped_deleted_run > 0) {
        message.warning(res.message)
      } else {
        message.success(res.message || `已恢复 ${res.restored} 条记录`)
      }
    } catch (error) {
      message.error(responseErrorText(error) || '恢复失败')
    }
  }

  const columns: ColumnsType<DailyFailureJob> = [
    {
      title: '日期',
      dataIndex: 'report_date',
      key: 'report_date',
      width: 108,
      render: (val: string | null | undefined) => val ? <span className="ci-num">{val}</span> : <Text type="secondary">—</Text>,
    },
    {
      title: '分支',
      key: 'branch',
      width: 136,
      ellipsis: true,
      render: (_: unknown, record) => {
        const br = resolveBranch(record) || record.source_branch
        return br ? <Tag style={{ marginInlineEnd: 0 }}>{br}</Tag> : <Text type="secondary">—</Text>
      },
    },
    {
      title: 'Run ID',
      dataIndex: 'run_id',
      key: 'run_id',
      width: 144,
      render: (runId: number, record) => (
        <Space direction="vertical" size={2}>
          <span className="ci-num">{runId}</span>
          {record.run_deleted && (
            <Tag color="warning" style={{ marginInlineEnd: 0, fontSize: 11 }}>
              所属 Workflow 已删除
            </Tag>
          )}
        </Space>
      ),
    },
    {
      title: '用例名称',
      key: 'case_name',
      width: 240,
      ellipsis: true,
      render: (_: unknown, record) => {
        const name = resolveModelName(record) || record.display_name || record.job_name
        return <Text title={name}>{name}</Text>
      },
    },
    {
      title: '删除人',
      dataIndex: 'deleted_by',
      key: 'deleted_by',
      width: 104,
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
        record.run_deleted ? (
          <Tooltip title="请先在「Workflow 状态 → 已删除」中恢复对应 Run">
            <Button
              type="link"
              size="small"
              icon={<RollbackOutlined />}
              disabled
              style={{ paddingInline: 4 }}
            >
              恢复
            </Button>
          </Tooltip>
        ) : (
          <Popconfirm
            title="确认恢复这条失败记录？"
            description="恢复后将重新出现在每日失败追踪列表并参与综合报告统计。"
            okText="恢复"
            cancelText="取消"
            onConfirm={() => void handleRestore([record.id])}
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
        )
      ),
    },
  ]

  return (
    <Drawer
      title={`已删除失败记录（${total}）`}
      open={open}
      onClose={onClose}
      width="min(1080px, 92vw)"
      destroyOnHidden={false}
    >
      {messageContext}
      <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
        <Text type="secondary" style={{ fontSize: 12 }}>
          已标记删除的失败记录不会出现在列表及综合报告统计中，重新同步也不会自动恢复；点击「恢复」可重新纳入追踪与统计。
        </Text>
        <div
          style={{
            display: 'flex',
            flexWrap: 'wrap',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: 8,
          }}
        >
          <Input.Search
            size="small"
            allowClear
            placeholder="搜索用例名称 / Run ID / 分支 / 删除人"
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
            style={{ width: 300 }}
          />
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
              title={`确认恢复选中的 ${selectedIds.length} 条失败记录？`}
              okText="恢复"
              cancelText="取消"
              disabled={selectedIds.length === 0}
              onConfirm={() => void handleRestore(selectedIds)}
            >
              <Button
                type="primary"
                size="small"
                icon={<RollbackOutlined />}
                disabled={selectedIds.length === 0}
                loading={restoreMutation.isPending}
              >
                批量恢复{selectedIds.length > 0 ? `（${selectedIds.length}）` : ''}
              </Button>
            </Popconfirm>
          </Space>
        </div>

        {query.isError && (
          <QueryFailure
            subject="已删除失败记录"
            error={query.error}
            hasData={!!query.data}
            retrying={query.isFetching}
            onRetry={query.refetch}
          />
        )}

        <Table<DailyFailureJob>
          rowKey="id"
          size="small"
          columns={columns}
          dataSource={items}
          loading={query.isLoading}
          locale={{
            emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无已标记删除的失败记录" />,
          }}
          rowSelection={{
            selectedRowKeys: selectedIds,
            onChange: (keys) => setSelectedIds(keys.map(Number)),
            getCheckboxProps: (record) => ({
              disabled: Boolean(record.run_deleted),
            }),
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
