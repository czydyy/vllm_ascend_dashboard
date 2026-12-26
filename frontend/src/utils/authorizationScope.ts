import type { QueryClient } from '@tanstack/react-query'
import type { UserResponse } from '../services/auth'

const SCOPE_KEY = 'dashboard.authorization-scope'
const SESSION_KEYS = ['issue_diagnosis_session_v1', 'release-analysis-data', 'cb_last_tab', 'cb_last_repo']

export function authorizationScope(user: Pick<UserResponse, 'id' | 'is_active' | 'authorization_version' | 'permissions'>) {
  return JSON.stringify([user.id, user.is_active, user.authorization_version, user.permissions])
}

// 仅清除业务数据，不重置主题和界面偏好。不能从浏览器存储推断任何权限。
export function clearPrivateSession() {
  try {
    for (const key of [SCOPE_KEY, ...SESSION_KEYS]) sessionStorage.removeItem(key)
  } catch { /* 部分浏览器禁用会话存储。 */ }
}

export function enterAuthorizationScope(client: QueryClient, scope: string) {
  client.removeQueries({ predicate: q => q.queryKey[0] !== 'current-user' })
  client.getMutationCache().clear()
  try {
    if (sessionStorage.getItem(SCOPE_KEY) === scope) return
    clearPrivateSession()
    sessionStorage.setItem(SCOPE_KEY, scope)
  } catch { /* 无法持久化时仍保留内存隔离。 */ }
}
