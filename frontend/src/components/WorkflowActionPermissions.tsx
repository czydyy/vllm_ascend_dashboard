import { useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, Button, Drawer, Flex, Input, Select, Table, Tabs, Tag, Tooltip, Typography } from 'antd'
import { PlusOutlined, ReloadOutlined, SafetyCertificateOutlined, SearchOutlined } from '@ant-design/icons'
import { getMembers, getPermissions, getRoles, type Member, type Role } from '../services/iam'
import { useCurrentUser } from '../hooks/useCurrentUser'
import { responseErrorText } from '../utils/requestError'
import { LoadingState, RefreshProgress } from './LoadingFeedback'
import WorkflowActionCredential from './WorkflowActionCredential'
import WorkflowActionGitHubPolicy from './WorkflowActionGitHubPolicy'
import ChangeDrawer, { type Editor } from './iam/ChangeDrawer'
import PermissionList from './iam/PermissionList'
import AuditHistory from './iam/AuditHistory'
import { expiredRoles, expiryLabel, permissionSources } from './iam/selection'

const pagination = { defaultPageSize: 15, hideOnSinglePage: true, showSizeChanger: false }
const tabs = [
  { key: 'roles', label: '角色' },
  { key: 'members', label: '成员与授权' },
  { key: 'audit', label: '变更记录' },
  { key: 'actions', label: 'Actions 策略' },
]

export default function WorkflowActionPermissions() {
  const { data: actor } = useCurrentUser()
  const enabled = actor?.role === 'super_admin'
  const client = useQueryClient()
  const [params, setParams] = useSearchParams()
  const selectedId = params.get('member')
  const tab = selectedId ? 'members' : tabs.find((t) => t.key === params.get('tab'))?.key ?? 'roles'
  const [search, setSearch] = useState('')
  const [editor, setEditor] = useState<Editor>()
  const [view, setView] = useState<Role | Member>()
  const [roleFilter, setRoleFilter] = useState<string>()
  const [actionsOnly, setActionsOnly] = useState(false)
  const catalog = useQuery({ queryKey: ['iam', 'permissions'], queryFn: getPermissions, enabled })
  const roleQuery = useQuery({ queryKey: ['iam', 'roles'], queryFn: getRoles, enabled })
  const memberQuery = useQuery({ queryKey: ['iam', 'users'], queryFn: getMembers, enabled })
  const queries = [catalog, roleQuery, memberQuery]
  const failed = queries.find((q) => q.isError)
  const refreshing = queries.some((q) => q.isFetching)
  const refresh = () => void client.invalidateQueries({ queryKey: ['iam'] })
  const members = memberQuery.data ?? []
  const roles = roleQuery.data ?? []
  const ownRoles = members.find((member) => member.id === actor?.id)?.roles ?? []
  const roleName = (code: string) => roles.find((role) => role.code === code)?.name ?? code
  const match = (value: string) => value.toLowerCase().includes(search.trim().toLowerCase())
  const switchTab = (key: string, role?: string) => {
    setParams({ tab: key })
    setSearch('')
    setActionsOnly(false)
    setRoleFilter(role)
  }
  const visibleMembers = members.filter((member) =>
    (!selectedId || member.id.toString() === selectedId) &&
    (!actionsOnly || member.actions_permission) &&
    (!roleFilter || member.roles.includes(roleFilter)) &&
    match(`${member.username} #${member.id}`),
  )

  if (!enabled) return null
  if (failed) return (
    <Alert type="error" showIcon message="权限数据加载失败" description={responseErrorText(failed.error)}
      action={<Button onClick={refresh}>重试</Button>} />
  )
  if (!catalog.data || !roleQuery.data || !memberQuery.data) return <LoadingState label="正在加载权限数据" />

  return (
    <div className="stripe-page-container ws-container-scope ws-stack">
      <div className="stripe-page-header" style={{ marginBottom: 0 }}>
        <h1 className="stripe-page-title"><SafetyCertificateOutlined className="stripe-page-icon" />权限中心</h1>
        <Link className="stripe-action-link" to="/admin/users">用户管理</Link>
      </div>
      <Tabs activeKey={tab} onChange={switchTab} items={tabs} />
      {tab === 'actions' ? (
        <section className="ws-bento-2col ws-bento-align-start" aria-label="Actions 凭据与 GitHub 安全策略">
          <WorkflowActionCredential />
          <WorkflowActionGitHubPolicy />
        </section>
      ) : tab === 'audit' ? <AuditHistory members={members} /> : (
        <section className="ws-section-card ws-section-card--flush" style={{ position: 'relative' }} aria-busy={refreshing}>
          {refreshing && <RefreshProgress label="正在刷新权限数据" />}
          <div className="ws-section-header">
            <Flex gap={8} align="center" wrap style={{ maxWidth: '100%' }}>
              <Input aria-label={tab === 'roles' ? '搜索角色' : '搜索成员'} value={search}
                style={{ width: 220, maxWidth: '100%' }} prefix={<SearchOutlined />}
                allowClear placeholder={tab === 'roles' ? '搜索角色名称或编码' : '搜索用户名或 ID'}
                onChange={(e) => setSearch(e.target.value)} />
              {tab === 'members' && (
                <>
                  <Select showSearch optionFilterProp="label" value={roleFilter} allowClear
                    aria-label="按角色筛选成员" placeholder="全部角色" onChange={setRoleFilter}
                    style={{ width: 168, maxWidth: '100%' }}
                    options={roles.map((r) => ({ label: r.name, value: r.code }))} />
                  <Button type={actionsOnly ? 'primary' : 'default'} aria-pressed={actionsOnly}
                    onClick={() => setActionsOnly(!actionsOnly)}>已授 Actions</Button>
                  {selectedId && <Button onClick={() => switchTab('members')}>查看所有成员</Button>}
                </>
              )}
            </Flex>
            <div className="ws-section-actions">
              <Button icon={<ReloadOutlined spin={refreshing} />} disabled={refreshing} onClick={refresh}>刷新</Button>
              {tab === 'roles' && <Button type="primary" icon={<PlusOutlined />} onClick={() => setEditor({})}>新建角色</Button>}
            </div>
          </div>
          <div className="ws-section-body">
            <div className="ws-table-scroll" tabIndex={0} role="region" aria-label={tab === 'roles' ? '角色列表' : '成员授权列表'}>
              {tab === 'roles' ? (
                <Table<Role> size="small" rowKey="code" pagination={pagination} scroll={{ x: 740 }}
                  dataSource={roles.filter((r) => match(`${r.name} ${r.code}`))}
                  columns={[
                    { title: '角色', dataIndex: 'name', width: 192, render: (_, role) => (
                      <Flex vertical style={{ overflowWrap: 'anywhere' }}>
                        <Typography.Text strong>{role.name}</Typography.Text>
                        <Typography.Text type="secondary">{role.code}</Typography.Text>
                      </Flex>
                    ) },
                    { title: '类型', width: 94, render: (_, role) => role.builtin ? <Tag>内置</Tag> : <Tag color="blue">自定义</Tag> },
                    { title: '职责说明', render: (_, role) => role.description || (role.builtin ? '系统维护，不可编辑' : '—') },
                    { title: '权限', width: 94, render: (_, role) =>
                      <Button type="link" size="small" onClick={() => setView(role)}>{role.permissions.length} 项</Button> },
                    { title: '成员', width: 94, render: (_, role) =>
                      <Button type="link" size="small" onClick={() => switchTab('members', role.code)}>{role.user_count} 人</Button> },
                    { title: '操作', width: 160, render: (_, role) => (
                      role.builtin ? <Button type="link" size="small" onClick={() => setView(role)}>查看权限</Button> :
                      <Flex gap={6} wrap>
                        <Tooltip title={ownRoles.includes(role.code) ? '不能修改自己持有的角色' : undefined}>
                          <Button size="small" disabled={ownRoles.includes(role.code)}
                            onClick={() => setEditor({ role })}>编辑</Button>
                        </Tooltip>
                        <Tooltip title={role.user_count ? '请先撤销该角色的所有成员授权' : undefined}>
                          <Button size="small" danger disabled={role.user_count > 0}
                            onClick={() => setEditor({ role, remove: true })}>删除</Button>
                        </Tooltip>
                      </Flex>
                    ) },
                  ]}
                />
              ) : (
                <Table<Member> size="small" rowKey="id" pagination={pagination} scroll={{ x: 780 }}
                  dataSource={visibleMembers}
                  columns={[
                    { title: '成员', width: 180, render: (_, member) => (
                      <Flex vertical style={{ overflowWrap: 'anywhere' }}>
                        <Typography.Text strong>{member.username}</Typography.Text>
                        <Typography.Text type="secondary">#{member.id} {!member.is_active && '· 已禁用'}</Typography.Text>
                      </Flex>
                    ) },
                    { title: '基础角色', width: 120, render: (_, member) => roleName(member.role) },
                    { title: '附加角色', render: (_, member) => {
                      const active = member.roles.filter((code) => code !== member.role)
                      const expired = expiredRoles(member)
                      return active.length || expired.length ? <Flex vertical gap={2}>
                        {active.map((code) => <span key={code}>{roleName(code)}
                          {member.role_expirations?.[code] && <Typography.Text type="secondary">
                            {' · 至 '}{expiryLabel(member.role_expirations[code])}
                          </Typography.Text>}
                        </span>)}
                        {expired.length > 0 && <Typography.Text type="secondary">已过期：{expired.map(roleName).join('、')}</Typography.Text>}
                      </Flex> : '—'
                    } },
                    { title: 'Actions 专项', width: 126, render: (_, member) => member.actions_permission ?
                      <Tag color="blue">已授权</Tag> : <Typography.Text type="secondary">未授权</Typography.Text> },
                    { title: '有效权限', width: 110, render: (_, member) =>
                      <Button size="small" type="link" onClick={() => setView(member)}>{member.permissions.length} 项</Button> },
                    { title: '操作', width: 184, render: (_, member) => (
                      <Flex gap={6} wrap>
                        <Button size="small" onClick={() => setView(member)}>查看</Button>
                        <Tooltip title={actor.id === member.id ? '不能修改自己的授权' : undefined}>
                          <Button size="small" disabled={actor.id === member.id}
                            onClick={() => setEditor({ member })}>调整授权</Button>
                        </Tooltip>
                      </Flex>
                    ) },
                  ]}
                />
              )}
            </div>
          </div>
        </section>
      )}
      {view && (
        <Drawer open width="min(100vw, 640px)" onClose={() => setView(undefined)}
          title={'username' in view ? `有效权限 · ${view.username}` : `角色权限 · ${view.name}`}>
          {'username' in view && (
            <Alert showIcon type={!view.is_active ? 'warning' : 'info'} style={{ marginBottom: 12 }}
              message={view.is_active ? `Actions 专项${view.actions_permission ? '已授权' : '未授权'}` : '账号已禁用，不具备业务权限'}
              description="以下是角色赋予的权限。实际操作还取决于专项授权、数据归属和任务状态。" />
          )}
          <PermissionList value={view.permissions} catalog={catalog.data}
            sources={'username' in view ? permissionSources(view, roles) : undefined} />
        </Drawer>
      )}
      {editor && <ChangeDrawer target={editor} catalog={catalog.data} roles={roles} onClose={() => setEditor(undefined)} />}
    </div>
  )
}
