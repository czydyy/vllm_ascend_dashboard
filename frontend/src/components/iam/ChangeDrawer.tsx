import { useState } from 'react'
import { Alert, App, Button, Checkbox, DatePicker, Drawer, Flex, Form, Input, Select, Switch } from 'antd'
import { ArrowRightOutlined } from '@ant-design/icons'
import { useQueryClient } from '@tanstack/react-query'
import { previewChange, type Member, type MemberDraft, type Permission, type Role, type RoleDraft } from '../../services/iam'
import { responseErrorText } from '../../utils/requestError'
import dayjs from 'dayjs'
import { expiredRoles, expiryLabel, selectedExpirations } from './selection'
import PermissionList from './PermissionList'
import ChangeSummary from './ChangeSummary'

export type Editor = { member: Member } | { role?: Role; remove?: boolean }

interface Props {
  target: Editor
  catalog: Permission[]
  roles: Role[]
  onClose: () => void
}

type Fields = Omit<RoleDraft, 'version'> & Omit<MemberDraft, 'authorization_version'>
type Review = Awaited<ReturnType<typeof previewChange>> & { draft: RoleDraft | MemberDraft }

// The footer button changes from Preview to Save. Don't leave keyboard focus there.
function focusReview(heading: HTMLHeadingElement | null) {
  if (!heading) return
  heading.closest('.ant-drawer-body')?.scrollTo({ top: 0, behavior: 'instant' })
  heading.focus({ preventScroll: true })
}

function ReviewField({ label, before, after }: { label: string; before?: string; after: string }) {
  return (
    <div className="iam-review-field">
      <span>{label}</span>
      {before !== undefined && before !== after
        ? <><span>{before}</span><ArrowRightOutlined aria-label="调整为" /><strong>{after}</strong></>
        : <span>{after}</span>}
    </div>
  )
}

export default function ChangeDrawer({ target, roles, catalog, onClose }: Props) {
  const { message } = App.useApp()
  const client = useQueryClient()
  const [form] = Form.useForm<Fields>()
  const [review, setReview] = useState<Review>()
  const [automatic, setAutomatic] = useState<Set<string>>(() => new Set())
  const [busy, setBusy] = useState(false)
  const [confirmed, setConfirmed] = useState(false)
  const [failure, setFailure] = useState('')
  const member = 'member' in target ? target.member : null
  const role = 'role' in target ? target.role : null
  const remove = 'remove' in target && target.remove
  const label = member ? `调整授权 · ${member.username}` : role?.builtin ? `调整授权 · ${role.name}` :
    role ? `${remove ? '删除' : '编辑'}角色 · ${role.name}` : '新建角色'
  const nameOf = (code: string) => roles.find((item) => item.code === code)?.name ?? code
  const selected: string[] = Form.useWatch('roles', form) ?? []
  const permissions: string[] | undefined = Form.useWatch('permissions', form)
  const unchanged = role?.builtin && (!permissions || (permissions.length === role.permissions.length &&
    permissions.every((code) => role.permissions.includes(code))))
  const expired = member ? expiredRoles(member) : []
  const listRoles = (codes: string[], expirations: Member['role_expirations']) =>
    codes.map((code) => `${nameOf(code)}（${expiryLabel(expirations?.[code])}）`).join('、') || '无'
  const preview = review?.preview
  const adminChange = preview?.role && preview.role.before !== preview.role.after &&
    [preview.role.before, preview.role.after].includes('super_admin')

  const requestPreview = async (data: Fields) => {
    if (busy) return
    const reason = data.reason.trim()
    const draft = member ? {
      role: data.role,
      roles: data.roles,
      role_expirations: selectedExpirations(data.roles, data.role_expirations),
      actions_permission: data.actions_permission,
      authorization_version: member.authorization_version,
      reason,
    } : {
      ...(role?.builtin ? { builtin: true, name: role.name, code: role.code, description: '' } : {
        name: data.name.trim(),
        code: data.code.trim(),
        description: data.description?.trim() ?? '',
      }),
      permissions: data.permissions,
      version: role?.version ?? 0,
      reason,
      remove: !!remove,
    }
    setBusy(true)
    setFailure('')
    try {
      const result = await previewChange(draft, member?.id)
      setConfirmed(false)
      setReview({ ...result, draft })
    } catch (error) {
      setFailure(responseErrorText(error) || '无法预览变更，请关闭后刷新并重试。')
    } finally {
      setBusy(false)
    }
  }

  const save = async () => {
    if (!review || busy || (adminChange && !confirmed)) return
    setBusy(true)
    try {
      await review.apply()
      for (const key of ['iam', 'users', 'workflow-actions-permission', 'workflow-action-admin-permissions']) {
        void client.invalidateQueries({ queryKey: [key] })
      }
      message.success('授权变更已保存')
      onClose()
    } catch (error) {
      setReview(undefined)
      setFailure(responseErrorText(error) || '保存未确认，请刷新核对最新授权再操作。')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Drawer
      open
      width={member || remove ? 'min(100vw, 680px)' : 'min(100vw, 1024px)'}
      title={review ? '确认授权变更' : label}
      styles={{ body: { paddingBlockStart: review ? 0 : undefined } }}
      onClose={onClose}
      closable={!busy}
      keyboard={!busy}
      maskClosable={!busy}
      footer={
        <Flex wrap gap={8} justify="flex-end">
          <Button disabled={busy} onClick={review ? () => setReview(undefined) : onClose}>
            {review ? '返回编辑' : '取消'}
          </Button>
          <Button type="primary" danger={!!remove || !!adminChange} loading={busy}
            disabled={review ? !!adminChange && !confirmed : unchanged} onClick={review ? save : () => form.submit()}>
            {review ? (remove ? '确认删除' : '确认保存') : '预览变更'}
          </Button>
        </Flex>
      }
    >
      {failure && <Alert showIcon type="error" message={failure} style={{ marginBottom: 12 }} />}
      <Form<Fields>
        style={{ display: review ? 'none' : undefined }}
        form={form}
        layout="vertical"
        disabled={busy}
        onFinish={requestPreview}
        initialValues={member ? {
          role: member.role,
          roles: member.roles.filter((code) => code !== member.role),
          role_expirations: selectedExpirations(member.roles.filter((code) => code !== member.role), member.role_expirations),
          actions_permission: member.actions_permission,
        } : { code: role?.code, name: role?.name, description: role?.description, permissions: role?.permissions ?? [] }}
      >
        {member ? (
          <>
            {!member.is_active && <Alert type="warning" showIcon message="该账号已禁用，授权将在账号启用后生效。" />}
            <Form.Item name="role" label="基础角色" rules={[{ required: true }]}>
              <Select options={roles.filter((r) => r.builtin).map((r) => ({ value: r.code, label: r.name }))} />
            </Form.Item>
            <Form.Item name="roles" label="附加角色" extra="可多选。到期时间按本地时间显示，留空为永久。">
              <Select mode="multiple" placeholder="选择自定义角色" optionFilterProp="label"
                options={roles.filter((r) => !r.builtin).map((r) => ({ value: r.code, label: `${r.name}（${r.code}）` }))} />
            </Form.Item>
            {expired.length > 0 && (
              <Alert type="warning" showIcon style={{ marginBottom: 12 }}
                message={`已过期：${expired.map(nameOf).join('、')}`}
                description="如需续期，请重新选择角色并设置有效期。保存后将移除未续期的过期授权。" />
            )}
            {selected.map((code) => (
              <Form.Item key={code} label={`${nameOf(code)} · 到期时间`} name={['role_expirations', code]}
                normalize={(value) => value?.toISOString() ?? null}
                getValueProps={(value) => ({ value: value ? dayjs(value) : null })}
                rules={[{ validator: (_, value) => !value || dayjs(value).isAfter(dayjs())
                  ? Promise.resolve() : Promise.reject(new Error('请选择未来的到期时间，或清空表示永久')) }]}>
                <DatePicker style={{ width: '100%' }} showTime placeholder="永久"
                  disabledDate={(day) => day.isBefore(dayjs(), 'day')} />
              </Form.Item>
            ))}
            <Form.Item name="actions_permission" label="Actions 专项授权" valuePropName="checked"
              extra="执行函数、重跑失败任务等需要同时具备对应操作权限和专项授权。">
              <Switch checkedChildren="已授权" unCheckedChildren="未授权" />
            </Form.Item>
          </>
        ) : role?.builtin ? (
          <>
            <Alert showIcon type="info" style={{ marginBottom: 16 }}
              message={`当前有 ${role.user_count} 名${role.name}。调整适用于现有和新增成员，不影响附加角色授权。`}
              description={role.code === 'user'
                ? '如需开放管理中心，请在「成员与授权」中为指定成员添加自定义角色。'
                : '管理中心需单独勾选。「用户与权限」仅限超级管理员。'} />
            <Form.Item name="permissions">
              <PermissionList catalog={catalog} baseRole={role.code} original={role.permissions}
                automatic={automatic} onAutomaticChange={setAutomatic} />
            </Form.Item>
          </>
        ) : (
          <>
            {remove && <Alert type="warning" showIcon message="将删除该自定义角色，删除后无法恢复。" />}
            <Form.Item name="name" label="角色名称" rules={[{ required: true, whitespace: true, message: '请输入名称' }]}>
              <Input maxLength={64} disabled={remove || busy} />
            </Form.Item>
            <Form.Item name="code" label="角色编码" rules={[
              { required: true, message: '请输入角色编码' },
              { pattern: /^[a-z][a-z0-9_-]{1,47}$/, message: '以小写字母开头，限 2–48 位小写字母、数字、下划线或短横线' },
              { validator: (_, code) => !role && roles.some((r) => r.code === code)
                ? Promise.reject(new Error('编码已使用，请更换')) : Promise.resolve() },
            ]}>
              <Input maxLength={48} placeholder="例如 ci_reviewer，创建后不可修改" disabled={!!role || busy} />
            </Form.Item>
            <Form.Item name="description" label="职责说明">
              <Input.TextArea maxLength={500} autoSize={{ minRows: 1, maxRows: 3 }} disabled={remove || busy} />
            </Form.Item>
            <Form.Item name="permissions" label="菜单与操作权限" hidden={!!remove}>
              <PermissionList catalog={catalog} original={role?.permissions}
                automatic={automatic} onAutomaticChange={setAutomatic} />
            </Form.Item>
          </>
        )}
        <Form.Item name="reason" label="变更原因" rules={[{ required: true, whitespace: true, message: '请填写变更原因' }]}>
          <Input.TextArea autoSize={{ minRows: 1, maxRows: 3 }} maxLength={500} placeholder="说明授权范围或调整原因，将写入变更记录" />
        </Form.Item>
      </Form>
      {review && preview && (
        <div className="iam-review">
          <div className="iam-review-heading">
            <h3 ref={focusReview} tabIndex={-1}>{label}</h3>
            <span>关联 {preview.affected_users} 人</span>
          </div>
          <div className="iam-review-details">
            {'role' in review.draft && member ? (
              <>
                <ReviewField label="基础角色" before={nameOf(member.role)} after={nameOf(review.draft.role)} />
                <ReviewField label="附加角色"
                  before={listRoles(member.roles.filter(code => code !== member.role), member.role_expirations)}
                  after={listRoles(review.draft.roles, review.draft.role_expirations)} />
                <ReviewField label="Actions 专项授权"
                  before={member.actions_permission ? '已授权' : '未授权'}
                  after={review.draft.actions_permission ? '已授权' : '未授权'} />
              </>
            ) : 'code' in review.draft && (
              <div>角色：{review.draft.name}（{review.draft.code}）{review.draft.description && ` · ${review.draft.description}`}</div>
            )}
            <div className="iam-review-field iam-review-field--wide">
              <span>变更原因</span><span>{review.draft.reason}</span>
            </div>
          </div>
          <ChangeSummary preview={preview} catalog={catalog} automatic={automatic} />
          {adminChange && <Checkbox checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)}>
            我确认变更此成员的超级管理员身份，已核实其管理范围
          </Checkbox>}
        </div>
      )}
    </Drawer>
  )
}
