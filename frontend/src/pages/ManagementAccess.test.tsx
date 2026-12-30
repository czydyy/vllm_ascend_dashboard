import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import { expect, it } from 'vitest'
import { getNavigation, getSectionMenu, getSectionTarget } from '../components/navigation'
import { canVisit, permissionCheck } from '../utils/routeAccess'
import ResourceDashboardConfig from './ResourceDashboardConfig'
import SmtpConfigPage from './SmtpConfig'

function render(page: ReactNode, permissions: string[]) {
  const client = new QueryClient({ defaultOptions: { queries: { refetchOnMount: false } } })
  client.setQueryData(['current-user'], { is_active: true, role: 'user', permissions })
  client.setQueryData(['smtp-config'], { smtp_host: 'example.invalid', smtp_port: 587 })
  client.setQueryData(['resource-clusters-admin'], [{ id: 1, name: 'demo', display_name: 'demo' }])
  try {
    return renderToStaticMarkup(
      <QueryClientProvider client={client}><MemoryRouter>{page}</MemoryRouter></QueryClientProvider>,
    )
  } finally {
    client.clear()
  }
}

it('only shows delegated management pages and drops stale destinations on revocation', () => {
  const can = permissionCheck(['feedback.read'], true)
  const navigation = getNavigation(can)
  const management = navigation.find(item => item.key === 'management')!
  expect(getSectionMenu(navigation, 'management').map(item => item.path)).toEqual(['/admin/feedback'])
  expect(getSectionTarget(management, can, '/admin/users/permissions')).toBe('/admin/feedback')
  for (const path of ['/admin/users', '/admin/users/permissions', '/admin/users/stats', '/admin/system']) {
    expect(canVisit(path, can)).toBe(false)
  }
  const revoked = permissionCheck([], true)
  expect(canVisit('/admin/feedback', revoked)).toBe(false)
  expect(getNavigation(revoked).some(item => item.key === 'management')).toBe(false)
})

it('keeps notification tests independent from channel configuration', () => {
  const panel = (...extra: string[]) => render(<SmtpConfigPage />, ['notify.read', ...extra])
  expect(panel()).not.toContain('测试短信')
  const sms = panel('notify.test')
  expect(sms).toContain('测试短信')
  expect(sms).not.toContain('保存配置')
  expect(sms).not.toContain('默认测试手机号')
  const mail = panel('notify.smtp_view', 'notify.smtp_test')
  expect(mail).toContain('测试连通性')
  expect(mail).not.toContain('保存配置')
  const editor = panel('notify.smtp_view', 'system.smtp')
  expect(editor).toContain('保存配置')
  expect(editor).not.toContain('测试连通性')
})

it('does not grant deletion or connectivity tests with cluster edits', () => {
  const page = (operation: string) => render(<ResourceDashboardConfig />, ['config.resource.read', operation])
  const edit = page('config.resource.edit')
  expect(edit).toContain('新增集群')
  expect(edit).not.toContain('删除')
  expect(edit).not.toContain('测试')
  const test = page('config.resource.test')
  expect(test).toContain('测试')
  expect(test).not.toContain('新增集群')
  expect(test).not.toContain('删除')
  expect(page('config.resource.delete')).toContain('删除')
})
