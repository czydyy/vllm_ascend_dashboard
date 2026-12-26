import { matchPath } from 'react-router-dom'
import menuPermissions from '../permissions.json'

export type Can = (code: string) => boolean

export function permissionCheck(codes: unknown): Can {
  const granted = new Set<string>(Array.isArray(codes) ? codes : [])
  return code => granted.has(code)
}

const menu = new Map(Object.entries(menuPermissions))
if (import.meta.env.DEV) menu.set('/logs', 'system.logs')

// 只有已登记的完整路由可继承菜单权限。不能用面包屑或父路径推断权限。
const routes: Array<[pattern: string, owner: keyof typeof menuPermissions, edit?: string]> = [
  ['/github-activity/:project', '/project'],
  ['/github-activity/:project/commits/:sha', '/project'],
  ['/pr-pipeline/:prNumber', '/pr-pipeline'],
  ['/ci/config/rules/new', '/ci/config', 'ci.config.edit'],
  ['/ci/config/rules/:ruleId/edit', '/ci/config', 'ci.config.edit'],
  ['/ci/runs/:runId', '/ci/workflow-status'],
  ['/ci/jobs/:jobId', '/ci/workflow-status'],
  ['/ci/jobs/:workflowName/:jobName', '/ci/workflow-status'],
  ['/workflow-actions/commands/new', '/workflow-actions/commands', 'actions.command.edit'],
  ['/workflow-actions/commands/:id/edit', '/workflow-actions/commands', 'actions.command.edit'],
  ['/image-build/collection/runs/:runId', '/image-build'],
  ['/daily-pipeline/cases/new', '/daily-pipeline/cases', 'daily.case.edit'],
  ['/daily-pipeline/cases/:caseId/edit', '/daily-pipeline/cases', 'daily.case.edit'],
  ['/daily-pipeline/issue-tracking/issues/:issueNumber/progress', '/daily-pipeline/issue-tracking'],
  ['/daily-pipeline/issue-tracking/cases/:failureId/progress', '/daily-pipeline/issue-tracking'],
  ['/daily-pipeline/collection/runs/:runId', '/daily-pipeline/collection'],
  ['/release-management/runs/:runId', '/release-management'],
  ['/contributor-board/detail/:login', '/contributor-board'],
  ['/upstream-test/version', '/upstream-test'],
  ['/upstream-test/ci', '/upstream-test'],
  ['/upstream-test/issues', '/upstream-test'],
  ['/upstream-test/landscape', '/upstream-test'],
  ['/upstream-test/feature-review', '/upstream-test'],
  ['/models/:id', '/models'],
  ['/daily-pipeline/trigger', '/daily-pipeline/configuration'],
  ['/daily-pipeline/processing-progress', '/daily-pipeline/issue-tracking'],
  ['/user-stats', '/admin/users/stats'],
  ['/admin/smtp-config', '/admin/notifications'],
]

export function canVisit(target: string, can: Can): boolean {
  const path = target.split(/[?#]/)[0].replace(/\/+$/, '') || '/'
  const direct = menu.get(path)
  if (direct) return can(direct)
  const rule = routes.find(([pattern]) => matchPath(pattern, path))
  if (!rule) return false
  const [, owner, edit] = rule
  return can(menuPermissions[owner]) && (!edit || can(edit))
}

export function firstAllowedPage(can: Can, group = ''): string | undefined {
  for (const [path, code] of menu) {
    if (path.startsWith(group + '/') && can(code)) return path
  }
}
