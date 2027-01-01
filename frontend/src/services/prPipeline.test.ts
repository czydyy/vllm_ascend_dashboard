import dayjs from 'dayjs'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { resolvePRFilters } from '../utils/prPipelineFilters'
import {
  getActivity,
  getBranches,
  getContributors,
  getList,
  getMetrics,
  getPRDetail,
  getWorkQueue,
} from './prPipeline'

const { get } = vi.hoisted(() => ({ get: vi.fn() }))
vi.mock('./api', () => ({ default: { get } }))

const signal = new AbortController().signal
const today = '2024-12-30'
const selected = { base_branch: ['main', 'release/1'], start_date: '2024-12-24', end_date: today }

beforeEach(() => {
  get.mockReset()
  get.mockResolvedValue({ data: {} })
})

describe('PR 流水线概览与效能指标', () => {
  it('交付事件按各自时间下钻，待办只按目标分支和原因，评审协作沿用日期与分支', async () => {
    await getActivity(selected, signal)
    await getList({ scope: selected, date_basis: 'merged', state: 'merged' }, signal)
    const queue = { base_branch: selected.base_branch, reason: 'ci_failed' as const, page: 1, page_size: 20 }
    await getWorkQueue(queue, signal)
    await getContributors(selected, signal, 'reviewer', 20, 20, undefined, 'avg_first_response_hours')
    expect(get.mock.calls.map(([url, config]) => [url, config.params])).toEqual([
      ['/pr-pipeline/activity', selected],
      ['/pr-pipeline/list', { ...selected, state: 'merged', date_basis: 'merged' }],
      ['/pr-pipeline/work-queue', queue],
      ['/pr-pipeline/contributors', { ...selected, type: 'reviewer', skip: 20, limit: 20, sort_by: 'avg_first_response_hours' }],
    ])
  })

  it('待办接口支持合并冲突、排序、搜索、活跃窗口与排除冲突参数，并兼容社区只读路径', async () => {
    const fullParams = {
      base_branch: ['main', 'releases/v0.35.0rc'],
      reason: 'conflict' as const,
      sort_by: 'updated_desc' as const,
      search: 'mrope',
      active_days: 30,
      exclude_conflicts: true,
      page: 2,
      page_size: 50,
    }
    await getWorkQueue(fullParams, signal, false)
    await getWorkQueue({ ...fullParams, sort_by: 'created_asc' }, signal, true)

    expect(get.mock.calls.map(([url, config]) => [url, config.params, config.paramsSerializer])).toEqual([
      ['/pr-pipeline/work-queue', fullParams, { indexes: null }],
      ['/community/pull-requests/work-queue', { ...fullParams, sort_by: 'created_asc' }, { indexes: null }],
    ])

    const notFound = { isAxiosError: true, response: { status: 404 } }
    get.mockRejectedValueOnce(notFound)
    await expect(getWorkQueue({ page: 1, page_size: 20 }, signal, true)).rejects.toBe(notFound)
  })

  it('待办接口错误直接抛出，不静默回退为空', async () => {
    const queue = { page: 1, page_size: 4 }
    for (const status of [404, 422, 401, 403, 500]) {
      const error = { isAxiosError: true, response: { status } }
      get.mockRejectedValueOnce(error)
      await expect(getWorkQueue(queue, signal)).rejects.toBe(error)
    }
    get.mockRejectedValueOnce(new Error('offline'))
    await expect(getWorkQueue(queue, signal)).rejects.toThrow('offline')
    expect(get).toHaveBeenCalledTimes(6)
  })

  it('快捷日期包含当天，按选择的创建日期与目标分支读取', async () => {
    const { scope } = resolvePRFilters({ preset: '7d', branches: ['release/1', 'main', 'main'] }, today)
    expect(scope).toEqual(selected)
    expect(resolvePRFilters({ preset: 'today', branches: [] }, today).scope).toEqual({ start_date: today, end_date: today })
    expect(resolvePRFilters({ preset: '30d', branches: [] }, today).scope.start_date).toBe('2024-12-01')
    expect(resolvePRFilters({ preset: 'all', branches: [] }, today).scope).toEqual({ all_time: true })
    const custom = resolvePRFilters({ preset: 'custom', branches: [], range: [dayjs('2024-11-01'), dayjs('2024-11-03')] }, today)
    expect(custom.scope).toEqual({ start_date: '2024-11-01', end_date: '2024-11-03' })
    await getActivity(scope, signal)
    await getMetrics(scope, signal)
    await getList({ scope, state: 'open', page: 2 }, signal)
    expect(get.mock.calls.map(([url]) => url)).toEqual([
      '/pr-pipeline/activity', '/pr-pipeline/metrics', '/pr-pipeline/list',
    ])
    for (const [, config] of get.mock.calls) {
      expect(config.params).toMatchObject(selected)
      expect(config.paramsSerializer).toEqual({ indexes: null })
    }
    expect(get.mock.calls[2][1].params).toEqual({ ...selected, state: 'open', page: 2 })
  })

  it('普通子页面请求不继承概览的筛选项', async () => {
    await getActivity(selected, signal)
    await getWorkQueue({ page: 1, page_size: 20 }, signal)
    await getList({ page: 1 }, signal)
    await getMetrics({ all_time: true }, signal)
    await getContributors(7, signal, 'author', 0, 20)
    expect(get.mock.calls.slice(1).map(([, config]) => config.params)).toEqual([
      { page: 1, page_size: 20 },
      { page: 1 },
      { all_time: true },
      { days: 7, type: 'author', skip: 0, limit: 20 },
    ])
  })

  it('分支与交付事件接口区分完整权限与社区只读路径，错误直接抛出', async () => {
    get.mockResolvedValueOnce({ data: ['main', 'release/1'] })
      .mockResolvedValueOnce({ data: ['main'] })
      .mockResolvedValueOnce({ data: { created: 3, merged: 2, closed: 1 } })

    expect(await getBranches(signal)).toEqual({ branches: ['main', 'release/1'] })
    expect(await getBranches(signal, true)).toEqual({ branches: ['main'] })
    expect(await getActivity(selected, signal, true)).toEqual({ created: 3, merged: 2, closed: 1 })

    expect(get.mock.calls.map(([url, config]) => [url, config.params, config.paramsSerializer])).toEqual([
      ['/pr-pipeline/branches', {}, { indexes: null }],
      ['/community/pull-requests/branches', {}, { indexes: null }],
      ['/community/pull-requests/activity', selected, { indexes: null }],
    ])

    for (const status of [403, 404, 422, 500]) {
      const error = { isAxiosError: true, response: { status } }
      get.mockRejectedValueOnce(error)
      await expect(getBranches(signal)).rejects.toBe(error)
    }
    expect(get).toHaveBeenCalledTimes(7)
  })

  it('PR 详情接口按编号请求详情数据', async () => {
    const detail = { pr_number: 42, title: 'Demo PR', state: 'open' }
    get.mockResolvedValueOnce({ data: detail })
    expect(await getPRDetail(42)).toEqual(detail)
    expect(get).toHaveBeenCalledWith('/pr-pipeline/42')
  })
})
