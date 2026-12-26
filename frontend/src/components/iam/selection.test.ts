import { describe, expect, it } from 'vitest'
import { changeSelection, expiredRoles, permissionSources, selectedExpirations } from './selection'
import type { Member, Permission, Role } from '../../services/iam'

const permission = (code: string, level: Permission['level'], ...requires: string[]): Permission =>
  ({ code, level, requires, name: code, description: '', feature: 'CI' })

const catalog = [
  permission('read', 'O'), permission('log', 'D', 'read'), permission('analyze', 'D', 'log'),
  permission('update', 'O', 'read'), permission('export', 'D', 'log'), permission('ops', 'M'),
  permission('super', 'S'), permission('external', 'N'), permission('admin_only', 'D', 'ops'),
]

describe('role selection', () => {
  it('adds dependencies but not sibling actions and removes transitive dependents', () => {
    const selection = changeSelection(catalog, ['update', 'read'], 'analyze', true)
    expect(selection).toEqual(['analyze', 'log', 'read', 'update'])
    expect(changeSelection(catalog, selection, 'log', false)).toEqual(['read', 'update'])
    expect(changeSelection(catalog, selection, 'read', false)).toEqual([])
  })

  it.each(['ops', 'super', 'external', 'missing', 'admin_only'])('cannot delegate %s', (key) => {
    expect(changeSelection(catalog, [], key, true)).toEqual([])
  })

  it('only attributes rights returned for this member, including multiple sources', () => {
    const roles: Role[] = ['admin', 'reviewer', 'unassigned'].map((code) => ({
      code, name: code, permissions: ['read', 'ops'], version: 1, builtin: code === 'admin', user_count: 1, description: '',
    }))
    const user: Member = {
      id: 4, username: 'test', is_active: true, role: 'admin', roles: ['admin', 'reviewer'],
      actions_permission: false, permissions: ['read'], authorization_version: 'v',
    }
    expect([...permissionSources(user, roles)]).toEqual([['read', ['admin', 'reviewer']]])
    expect(permissionSources({ ...user, permissions: [], is_active: false }, roles).size).toBe(0)
  })
  it('preserves selected deadlines and never reactivates expired or removed grants', () => {
    const end = '2028-01-02T03:04:05.000Z'
    const member: Member = {
      id: 1, username: 'dev', is_active: true, role: 'user', roles: ['user', 'ops', 'tester'],
      actions_permission: false, permissions: [], authorization_version: 'v1',
      role_expirations: { ops: end, tester: null, past: '2001-01-01T00:00:00Z' },
    }
    expect(expiredRoles(member)).toEqual(['past'])
    expect(selectedExpirations(['ops', 'new'], member.role_expirations)).toEqual({ ops: end, new: null })
    expect(selectedExpirations([], member.role_expirations)).toEqual({})
  })
})
