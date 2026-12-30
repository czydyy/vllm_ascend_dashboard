import api from './api'
import type { UserRole } from './users'

export interface Permission {
  code: string
  name: string
  description: string
  feature: string
  level: 'O' | 'D' | 'M' | 'G' | 'S' | 'N'
  recent_login?: boolean
  requires: string[]
}

export interface Role {
  code: string
  name: string
  description: string
  permissions: string[]
  builtin: boolean
  version: number
  user_count: number
}

export interface Member {
  id: number
  username: string
  role: UserRole
  roles: string[]
  role_expirations?: Record<string, string | null>
  is_active: boolean
  actions_permission: boolean
  permissions: string[]
  authorization_version: string
}

export interface AuditEntry {
  id: number
  actor_id: number | null
  action: string
  target: string
  before: Record<string, unknown>
  after: Record<string, unknown>
  reason: string
  created_at: string
}

type Change<T> = { before: T; after: T }
export interface Preview {
  added: string[]
  removed: string[]
  affected_users: number
  preview_token: string
  actions_permission?: Change<boolean>
  role?: Change<UserRole>
  role_expirations?: Change<Record<string, string | null>>
}

export type RoleDraft = Pick<Role, 'code' | 'name' | 'description' | 'permissions' | 'version'> & {
  reason: string
  builtin?: boolean
  remove?: boolean
}
export type MemberDraft = Pick<Member, 'role' | 'roles' | 'role_expirations' | 'actions_permission' | 'authorization_version'> & {
  reason: string
}

export const getPermissions = async () => (await api.get<{ items: Permission[] }>('/iam/permissions')).data.items
export const getRoles = async () => (await api.get<{ items: Role[] }>('/iam/roles')).data.items
export const getMembers = async () => (await api.get<{ items: Member[] }>('/iam/users')).data.items
export const AUDIT_LIMIT = 50
export const getAudit = async (beforeId?: number) => (
  await api.get<{ items: AuditEntry[] }>('/iam/audit', { params: { before_id: beforeId, limit: AUDIT_LIMIT } })
).data.items

// A preview holds the exact reviewed payload. Subsequent edits must request a new preview.
export async function previewChange(body: RoleDraft | MemberDraft, userId?: number) {
  if (('role' in body) !== (userId !== undefined)) throw new Error('授权对象不匹配')
  const target = userId === undefined ? '/iam/roles' : `/iam/users/${userId}`
  const snapshot = structuredClone(body)
  const { data } = await api.post<Preview>(`${target}/preview`, snapshot)
  if (!data.preview_token) throw new Error('缺少确认凭据，请重新预览')
  return {
    preview: data,
    apply: async () => {
      const url = userId === undefined ? target : `${target}/roles`
      await api.put(url, { ...snapshot, preview_token: data.preview_token })
    },
  }
}
