import { QueryClient, QueryObserver } from '@tanstack/react-query'
import { describe, expect, it, vi } from 'vitest'
import { refreshPRView } from './usePRPipeline'

vi.mock('../services/prPipeline', () => ({}))

describe('PR 页面刷新', () => {
  it.each([
    ['overview', ['branches', 'overview', 'trends', 'activity', 'queue']],
    ['metrics', ['branches', 'metrics']],
    ['kanban', ['branches', 'queue', 'kanban']],
    ['list', ['branches', 'list']],
    ['contributors', ['branches', 'author', 'reviewer']],
  ] as const)('只重新请求 %s 正在展示的数据', async (view, expected) => {
    const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } })
    const scope = { start_date: '2024-12-24', end_date: '2024-12-30', base_branch: ['main'] }
    const keys = {
      branches: ['pr-pipeline-branches'],
      overview: ['pr-pipeline-overview', scope],
      trends: ['pr-pipeline-trends', scope],
      activity: ['pr-pipeline-activity', scope],
      queue: ['pr-pipeline-work-queue', { base_branch: ['main'] }],
      metrics: ['pr-pipeline-metrics', scope],
      kanban: ['pr-pipeline-kanban', 'open', false, 20],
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
