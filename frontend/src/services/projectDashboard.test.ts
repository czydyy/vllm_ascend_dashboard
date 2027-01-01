import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fixLocalCache, rebuildLocalCache } from './projectDashboard'

const { post } = vi.hoisted(() => ({
  post: vi.fn(),
}))

vi.mock('./api', () => ({
  default: { post },
}))

beforeEach(() => {
  post.mockReset()
})

describe('projectDashboard cache actions', () => {
  it('posts to /project-dashboard/github-cache/fix when fixing local git cache', async () => {
    const payload = { success: true, message: 'Repository mirror refresh/verification queued' }
    post.mockResolvedValueOnce({ data: payload })

    const result = await fixLocalCache()

    expect(post).toHaveBeenCalledTimes(1)
    expect(post).toHaveBeenCalledWith('/project-dashboard/github-cache/fix')
    expect(result).toEqual(payload)
  })

  it('posts to /project-dashboard/cache/rebuild when rebuilding local git cache', async () => {
    const payload = { success: true, message: 'Repository mirror refresh/verification queued' }
    post.mockResolvedValueOnce({ data: payload })

    const result = await rebuildLocalCache()

    expect(post).toHaveBeenCalledTimes(1)
    expect(post).toHaveBeenCalledWith('/project-dashboard/cache/rebuild')
    expect(result).toEqual(payload)
  })
})
