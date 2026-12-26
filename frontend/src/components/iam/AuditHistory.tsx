import { useState } from 'react'
import { useInfiniteQuery } from '@tanstack/react-query'
import { Alert, Button, Empty, Flex, Input, Table, Typography } from 'antd'
import { ReloadOutlined, SearchOutlined } from '@ant-design/icons'
import { AUDIT_LIMIT, getAudit, type AuditEntry, type Member } from '../../services/iam'
import { responseErrorText } from '../../utils/requestError'
import { formatTimezone } from '../../utils/timezone'
import { LoadingState } from '../LoadingFeedback'

const labels: Record<string, string> = {
  'role.create': '创建角色',
  'role.update': '修改角色',
  'role.delete': '删除角色',
  'user.grants': '调整成员授权',
  'iam.user.status': '调整账号状态',
  'iam.user.create': '创建成员',
  'iam.user.delete': '删除成员',
  'iam.user.import': '导入成员',
  'iam.user.edit': '编辑资料',
  'iam.user.reset': '重置密码',
}

const fields: Record<string, string> = {
  name: '名称', description: '说明', role: '基础角色', roles: '角色', actions_permission: 'Actions 专项',
  is_active: '账号启用', permissions: '权限', created: '新增人数', updated: '更新人数', fields: '更新字段',
}

function describe(value: unknown) {
  if (typeof value === 'boolean') return value ? '是' : '否'
  return (Array.isArray(value) ? value.join('、') : String(value ?? '')) || '—'
}

function Changes({ entry }: { entry: AuditEntry }) {
  const rows = Object.keys(fields).filter((field) => describe(entry.before[field]) !== describe(entry.after[field]))
  if (!rows.length) return <Typography.Text type="secondary">未记录字段差异</Typography.Text>
  return (
    <Flex vertical gap={8} style={{ overflowWrap: 'anywhere' }}>
      {rows.map((field) => {
        const prev = entry.before[field]
        const next = entry.after[field]
        if (field === 'permissions') {
          const oldSet: string[] = Array.isArray(prev) ? prev : []
          const newSet: string[] = Array.isArray(next) ? next : []
          return <div key={field}>
            <div>新增权限：{describe(newSet.filter((p) => !oldSet.includes(p)))}</div>
            <div>移除权限：{describe(oldSet.filter((p) => !newSet.includes(p)))}</div>
          </div>
        }
        return <div key={field}>{fields[field]}：{describe(prev)} → {describe(next)}</div>
      })}
    </Flex>
  )
}

export default function AuditHistory({ members }: { members: Member[] }) {
  const [search, setSearch] = useState('')
  const query = useInfiniteQuery({
    queryKey: ['iam', 'audit'],
    queryFn: ({ pageParam }) => getAudit(pageParam),
    initialPageParam: undefined as number | undefined,
    getNextPageParam: (items) => items.length < AUDIT_LIMIT ? undefined : items[items.length - 1].id,
  })
  if (query.isPending) return <LoadingState label="正在加载变更记录" />
  const actor = (id: number | null) => members.find((m) => m.id === id)?.username ?? (id == null ? '系统' : `#${id}`)
  const target = (key: string) => /^(user:)?\d+$/.test(key) ? actor(Number(key.replace('user:', ''))) : key
  const items = query.data?.pages.flat().filter((row) =>
    [actor(row.actor_id), row.target, target(row.target), row.action, labels[row.action], row.reason]
      .join(' ').toLowerCase().includes(search.trim().toLowerCase()))
  return (
    <section className="ws-section-card ws-section-card--flush">
      <div className="ws-section-header">
        <Input prefix={<SearchOutlined />} placeholder="搜索已加载的变更记录" aria-label="搜索已加载的变更记录"
          allowClear style={{ width: 260, maxWidth: '100%' }} value={search} onChange={(e) => setSearch(e.target.value)} />
        <Button disabled={query.isFetching} icon={<ReloadOutlined spin={query.isFetching} />}
          onClick={() => void query.refetch()}>刷新</Button>
      </div>
      {query.isError && <Alert type="error" showIcon message={responseErrorText(query.error) || '变更记录读取失败，请重试'} />}
      {query.data && (
        <div className="ws-section-body">
          <Table<AuditEntry>
            rowKey="id" dataSource={items} size="small" pagination={false} scroll={{ x: 760 }}
            locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={search ? '未找到匹配的记录' : '暂无变更记录'} /> }}
            expandable={{ expandedRowRender: (entry) => <Changes entry={entry} /> }}
            columns={[
              { title: '变更时间', width: 178, render: (_, row) => formatTimezone(row.created_at) },
              { title: '操作人', width: 132, render: (_, row) => actor(row.actor_id) },
              { title: '操作', width: 142, render: (_, row) => labels[row.action] ?? row.action },
              { title: '目标', width: 148, render: (_, row) => target(row.target) },
              { title: '变更原因', dataIndex: 'reason' },
            ]}
          />
          {query.hasNextPage && <Flex justify="center" style={{ padding: 12 }}>
            <Button loading={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}>加载更早记录</Button>
          </Flex>}
        </div>
      )}
    </section>
  )
}
