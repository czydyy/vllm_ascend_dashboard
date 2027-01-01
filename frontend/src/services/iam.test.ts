import { beforeEach, describe, expect, it, vi } from 'vitest'
import { previewChange, type MemberDraft } from './iam'
import { batchUserStatus, createUser, updateUser } from './users'

const api = vi.hoisted(() => ({ post: vi.fn(), put: vi.fn() }))
vi.mock('./api', () => ({ default: api }))

beforeEach(() => {
  vi.clearAllMocks()
  api.post.mockResolvedValue({ data: { preview_token: 'abc' } })
  api.put.mockResolvedValue({ data: { ok: true } })
})

describe('IAM authorization writes', () => {
  it('requires a member preview and commits the reviewed payload with its version', async () => {
    const body: MemberDraft = { role: 'user', roles: ['triage'], actions_permission: false, authorization_version: 'v2', reason: '排障' }
    const review = await previewChange(body, 10)
    expect(api.post).toHaveBeenCalledWith('/iam/users/10/preview', body)
    expect(api.put).not.toHaveBeenCalled()
    body.roles.push('another')
    await review.apply()
    expect(api.put).toHaveBeenCalledWith('/iam/users/10/roles', { ...body, roles: ['triage'], preview_token: 'abc' })
  })

  it('uses role preview even when deleting and refuses missing confirmation receipts', async () => {
    const body = { name: '临时', code: 'temp', description: '', permissions: [], version: 3, reason: '已到期', remove: true }
    api.post.mockResolvedValueOnce({ data: {} })
    await expect(previewChange(body)).rejects.toThrow()
    expect(api.put).not.toHaveBeenCalled()
    await (await previewChange(body)).apply()
    expect(api.post).toHaveBeenCalledWith('/iam/roles/preview', body)
    expect(api.put).toHaveBeenCalledWith('/iam/roles', { ...body, preview_token: 'abc' })
  })

  it('keeps role, identity, status and Actions grants out of profile writes', async () => {
    const input = { username: 'alice', email: 'alice@example.org', password: 'sample', role: 'admin', is_active: true, actions_permission: true }
    await createUser(input)
    expect(api.post).toHaveBeenCalledWith('/users', { username: input.username, password: input.password, email: input.email })
    await updateUser(5, input)
    expect(api.put).toHaveBeenCalledWith('/users/5', { email: input.email })
    await batchUserStatus([5], false, ' 离职 ')
    expect(api.post).toHaveBeenCalledWith('/users/batch-status', { ids: [5], is_active: false, reason: '离职' })
  })
})
