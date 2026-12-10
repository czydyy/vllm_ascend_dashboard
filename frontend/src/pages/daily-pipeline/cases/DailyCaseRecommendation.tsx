import { useState } from 'react'
import { EyeOutlined } from '@ant-design/icons'
import { Alert, Button, Drawer, Empty, Space, Switch, Table, Typography } from 'antd'
import { useQuery } from '@tanstack/react-query'
import { getDailyRecommendedCases } from '../../../services/dailyPipeline'
import { formatCollectionTime } from '../collection/collectionDisplay'

interface Props {
  id?: string
  value?: boolean
  savedValue?: boolean
  disabled?: boolean
  onChange?: (value: boolean) => void
}

export default function DailyCaseRecommendation({ id, value, savedValue, disabled, onChange }: Props) {
  const [open, setOpen] = useState(false)
  const preview = useQuery({
    queryKey: ['daily-pipeline', 'cases', 'recommendations'],
    queryFn: ({ signal }) => getDailyRecommendedCases(signal),
    enabled: open,
    staleTime: 0,
    refetchOnWindowFocus: false,
    refetchInterval: open ? 10_000 : false,
    retry: false,
  })

  const result = preview.data
  const analyzing = result?.status === 'queued' || result?.status === 'running'

  return <>
    <Space align="center" size={12}>
      <Switch id={id} checked={value ?? savedValue ?? false} disabled={disabled} onChange={onChange} aria-label="Agent 推荐" />
      <Button type="link" htmlType="button" aria-haspopup="dialog" icon={<EyeOutlined />} onClick={() => setOpen(true)}>预览</Button>
    </Space>
    <Drawer title="当前推荐用例" placement="right" width={680} styles={{ wrapper: { maxWidth: '100vw' } }}
      open={open} onClose={() => setOpen(false)} destroyOnHidden>
      {preview.isError && !preview.isFetching ? (
        <Alert type="error" showIcon message="推荐用例读取失败" action={
          <Button size="small" onClick={() => void preview.refetch()}>重试</Button>
        } />
      ) : (
        <Space direction="vertical" size={12} style={{ width: '100%' }}>
          {result?.error && <Alert type="error" showIcon message={result.error} />}
          {analyzing && <Typography.Text type="secondary">正在更新推荐用例</Typography.Text>}
          {result?.scheduledAt && <Typography.Text type="secondary">
            计划 {formatCollectionTime(result.scheduledAt)} 触发的 Daily 正在等待推荐分析
          </Typography.Text>}
          {result?.scannedAt && <Typography.Text type="secondary">PR 扫描截至 {formatCollectionTime(result.scannedAt)}</Typography.Text>}
          <Table
            size="small"
            loading={preview.isLoading}
            pagination={false}
            dataSource={result?.cases}
            rowKey={(item) => JSON.stringify([item.hardware, item.name])}
            locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无推荐用例" /> }}
            columns={[
              { title: '用例名称', dataIndex: 'name' },
              { title: '硬件类型', dataIndex: 'hardware', width: 96 },
              { title: '关联 PR', dataIndex: 'prNumbers', render: (numbers?: number[]) => numbers?.map((number) => '#' + number).join('、') || '—' },
              { title: '推荐原因', dataIndex: 'reason', render: (reason?: string) => reason || '—' },
            ]}
          />
        </Space>
      )}
    </Drawer>
  </>
}
