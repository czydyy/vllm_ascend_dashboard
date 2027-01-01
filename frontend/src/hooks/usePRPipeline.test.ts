import { QueryClient, QueryClientProvider, QueryObserver } from '@tanstack/react-query'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { PRScope, PRWorkQueue, PRWorkQueueParams } from '../services/prPipeline'
import { refreshPRView, usePRActivity, usePRPipelineBranches, usePRWorkQueue } from './usePRPipeline'

const { getActivity, getBranches, getWorkQueue } = vi.hoisted(() => ({
  getActivity: vi.fn(),
  getBranches: vi.fn(),
  getWorkQueue: vi.fn(),
}))
vi.mock('../services/prPipeline', () => ({ getActivity, getBranches, getWorkQueue }))

beforeEach(() => {
  getActivity.mockReset()
  getBranches.mockReset()
  getWorkQueue.mockReset()
})

describe('PR 页面刷新', () => {
  it.each([
    ['overview', ['branches', 'activity', 'queue']],
    ['metrics', ['branches', 'metrics']],
    ['kanban', ['branches', 'queue']],
    ['list', ['branches', 'list']],
    ['contributors', ['branches', 'author', 'reviewer']],
  ] as const)('只重新请求 %s 正在展示的数据', async (view, expected) => {
    const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } })
    const scope = { start_date: '2024-12-24', end_date: '2024-12-30', base_branch: ['main'] }
    const keys = {
      branches: ['pr-pipeline-branches'],
      activity: ['pr-pipeline-activity', scope],
      queue: ['pr-pipeline-work-queue', { base_branch: ['main'] }],
      metrics: ['pr-pipeline-metrics', scope],
      list: ['pr-pipeline-list', { scope, state: 'open', page: 2 }],
      author: ['pr-pipeline-contributors', scope, 'author'],
      reviewer: ['pr-pipeline-contributors', scope, 'reviewer'],
      sync: ['pr-pipeline-sync-status'],
      detail: ['pr-pipeline-detail', 7],
    }
    const calls: string[] = []
    const unsubscribe = Object.entries(keys).map(([name, queryKey]) =>
      new QueryObserver(client, {
        queryKey, initialData: 0, queryFn: async () => calls.push(name),
      }).subscribe(() => {}),
    )
    await client.fetchQuery({
      queryKey: ['pr-pipeline-metrics', { all_time: true }], queryFn: async () => calls.push('oldPeriod'),
    })
    calls.length = 0
    await refreshPRView(client, view)
    expect(calls).toEqual(expected)
    unsubscribe.forEach(stop => stop())
    client.clear()
  })

  it('keeps the last successful value and reports a refresh failure', async () => {
    const client = new QueryClient()
    const key = ['pr-pipeline-metrics', { all_time: true }]
    const stop = new QueryObserver(client, {
      queryKey: key, initialData: 47, staleTime: Infinity, retry: false,
      queryFn: async () => { throw new Error('offline') },
    }).subscribe(() => {})
    await expect(refreshPRView(client, 'metrics')).rejects.toThrow('offline')
    expect(client.getQueryData(key)).toBe(47)
    stop()
    client.clear()
  })
})

describe('usePRWorkQueue', () => {
  const sampleQueue: PRWorkQueue = {
    open_count: 10,
    draft_count: 2,
    total: 8,
    matched: 1,
    counts: {
      first_review: 1,
      reviewing: 2,
      changes: 1,
      ci_failed: 1,
      ci_running: 0,
      ci_unknown: 0,
      conflict: 1,
      verify: 2,
    },
    items: [
      {
        pr_number: 42,
        title: 'Demo PR',
        author: 'demo',
        base_branch: 'main',
        created_at: '2026-08-01T00:00:00Z',
        updated_at: '2026-08-30T10:00:00Z',
        has_conflict: true,
        reasons: ['conflict'],
      },
    ],
  }

  function Probe({ params }: { params: PRWorkQueueParams }) {
    const query = usePRWorkQueue(params)
    return createElement('span', null, query.data?.matched ?? 'empty')
  }

  it('forwards full filter params and uses full vs community mode according to pr.read permission', async () => {
    const params: PRWorkQueueParams = {
      base_branch: ['main'],
      reason: 'conflict',
      sort_by: 'created_asc',
      search: 'demo',
      active_days: 30,
      exclude_conflicts: true,
      page: 2,
      page_size: 50,
    }
    getWorkQueue.mockResolvedValue(sampleQueue)

    const fullClient = new QueryClient()
    fullClient.setQueryData(['current-user'], { is_active: true, permissions: ['pr.read'] })
    try {
      renderToStaticMarkup(
        createElement(QueryClientProvider, { client: fullClient }, createElement(Probe, { params })),
      )
      const fullQuery = fullClient.getQueryCache().find({ queryKey: ['pr-pipeline-work-queue', params], exact: true })
      expect(fullQuery).toBeDefined()
      await fullQuery?.fetch()
      expect(getWorkQueue).toHaveBeenLastCalledWith(params, expect.any(AbortSignal), false)
    } finally {
      fullClient.clear()
    }

    const communityClient = new QueryClient()
    communityClient.setQueryData(['current-user'], { is_active: true, permissions: ['community.pr.read'] })
    try {
      renderToStaticMarkup(
        createElement(QueryClientProvider, { client: communityClient }, createElement(Probe, { params })),
      )
      const summaryQuery = communityClient.getQueryCache().find({
        queryKey: ['pr-pipeline-work-queue', params, 'summary'],
        exact: true,
      })
      expect(summaryQuery).toBeDefined()
      await summaryQuery?.fetch()
      expect(getWorkQueue).toHaveBeenLastCalledWith(params, expect.any(AbortSignal), true)
    } finally {
      communityClient.clear()
    }
  })

  it('uses full vs community summary mode for usePRPipelineBranches and usePRActivity', async () => {
    const scope: PRScope = { all_time: true, base_branch: ['main'] }
    getBranches.mockResolvedValue({ branches: ['main'] })
    getActivity.mockResolvedValue({ created: 5, merged: 3, closed: 1 })

    function SummaryProbe() {
      const branches = usePRPipelineBranches(true)
      const activity = usePRActivity(scope)
      return createElement('span', null, `${branches.data?.branches.length ?? 0}:${activity.data?.created ?? 0}`)
    }

    const fullClient = new QueryClient()
    fullClient.setQueryData(['current-user'], { is_active: true, permissions: ['pr.read'] })
    try {
      renderToStaticMarkup(
        createElement(QueryClientProvider, { client: fullClient }, createElement(SummaryProbe)),
      )
      await fullClient.getQueryCache().find({ queryKey: ['pr-pipeline-branches'], exact: true })?.fetch()
      await fullClient.getQueryCache().find({ queryKey: ['pr-pipeline-activity', scope], exact: true })?.fetch()
      expect(getBranches).toHaveBeenLastCalledWith(expect.any(AbortSignal), false)
      expect(getActivity).toHaveBeenLastCalledWith(scope, expect.any(AbortSignal), false)
    } finally {
      fullClient.clear()
    }

    const communityClient = new QueryClient()
    communityClient.setQueryData(['current-user'], { is_active: true, permissions: ['community.pr.read'] })
    try {
      renderToStaticMarkup(
        createElement(QueryClientProvider, { client: communityClient }, createElement(SummaryProbe)),
      )
      await communityClient.getQueryCache().find({ queryKey: ['pr-pipeline-branches', 'summary'], exact: true })?.fetch()
      await communityClient.getQueryCache().find({ queryKey: ['pr-pipeline-activity', scope, 'summary'], exact: true })?.fetch()
      expect(getBranches).toHaveBeenLastCalledWith(expect.any(AbortSignal), true)
      expect(getActivity).toHaveBeenLastCalledWith(scope, expect.any(AbortSignal), true)
    } finally {
      communityClient.clear()
    }
  })
})
