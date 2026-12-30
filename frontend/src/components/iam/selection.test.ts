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
  it('offers management pages to custom and admin policies but not to the base member policy', () => {
    const management = [
      permission('feedback.read', 'G'), permission('feedback.reply', 'G', 'feedback.read'),
      permission('feedback.delete', 'G', 'feedback.read'), permission('iam.user.read', 'S'),
    ]
    const codes = management.map(item => item.code)
    for (const baseRole of [undefined, 'admin']) {
      const reply = changeSelection(management, [], 'feedback.reply', true, baseRole)
      expect(reply).toEqual(['feedback.read', 'feedback.reply'])
      expect(changeSelection(management, reply, 'feedback.read', false, baseRole)).toEqual([])
      expect(changeSelection(management, [], codes, true, baseRole))
        .toEqual(['feedback.delete', 'feedback.read', 'feedback.reply'])
    }
    expect(changeSelection(management, [], codes, true, 'user')).toEqual([])
  })

  it('adds dependencies but not sibling actions and removes transitive dependents', () => {
    const selection = changeSelection(catalog, ['update', 'read'], 'analyze', true)
    expect(selection).toEqual(['analyze', 'log', 'read', 'update'])
    expect(changeSelection(catalog, selection, 'log', false)).toEqual(['read', 'update'])
    expect(changeSelection(catalog, selection, 'read', false)).toEqual([])
  })

  it('selects the entire page from a partial selection and leaves unrelated grants intact', () => {
    const report = [
      permission('summary', 'D'), permission('full', 'O'), permission('collect', 'D', 'full'),
      permission('analyze', 'D', 'full'), permission('export', 'D', 'full'),
    ]
    const all = [...report, permission('other', 'O')]
    const codes = report.map(p => p.code)
    const granted = changeSelection(all, ['summary', 'other'], codes, true)
    expect(granted).toEqual([...codes, 'other'].sort())
    expect(changeSelection(all, granted, codes, false)).toEqual(['other'])
  })

  it('applies scoped batches once, including dependencies but never restricted grants', () => {
    const matching = ['export', 'analyze', 'ops', 'external', 'super']
    const next = changeSelection(catalog, ['update', 'read'], matching, true, 'user')
    expect(next).toEqual(['analyze', 'export', 'log', 'read', 'update'])
    expect(changeSelection(catalog, next, ['log', 'export'], false)).toEqual(['read', 'update'])
    expect(changeSelection(catalog, [], matching, true, 'admin')).toEqual(['analyze', 'export', 'log', 'ops', 'read'])
  })

  it.each(['ops', 'super', 'external', 'missing', 'admin_only'])('cannot delegate %s', (key) => {
    expect(changeSelection(catalog, [], key, true)).toEqual([])
  })

  it('keeps operations grants when editing admin pages, never exposing protected permissions', () => {
    expect(changeSelection(catalog, ['ops'], 'read', true, 'admin')).toEqual(['ops', 'read'])
    expect(changeSelection(catalog, [], 'admin_only', true, 'admin')).toEqual(['admin_only', 'ops'])
    expect(changeSelection(catalog, [], 'ops', true, 'user')).toEqual([])
    expect(changeSelection(catalog, [], 'super', true, 'admin')).toEqual([])
    expect(changeSelection(catalog, [], 'external', true, 'admin')).toEqual([])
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
