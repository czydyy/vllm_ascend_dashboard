import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { describe, expect, it } from 'vitest'
import {
  changeRanking, contributorDetailPath, contributorPath, defaultRanking, distributionAxis,
  isSyncActive, legacyContributorLocation, rankingRequest, syncPollInterval, syncRetryRequest,
} from '../utils/contributorBoardState'
import { contributorViews, type ContributorView } from '../utils/contributorViews'
import ContributorBoard, { ContributorDetailPage } from './ContributorBoard'

const repo = 'example/repo'
const repoSearch = '?repo=example%2Frepo'
const read = 'contributor.read'
const view = (id: ContributorView['id']) => contributorViews.find(item => item.id === id)!

function render(id: ContributorView['id'] | 'detail', permissions: string[], yAxis = 'review_ratio') {
  const client = new QueryClient({ defaultOptions: { queries: { refetchOnMount: false } } })
  client.setQueryData(['current-user'], { is_active: true, permissions })
  client.setQueryData(['contributor-board', 'repos'], { repos: [repo] })
  client.setQueryData(['contributor-board', 'quadrant', repo], { y_axis_type: yAxis, quad_y: 0.5, points: [], quadrant_counts: {} })
  client.setQueryData(['contributor-board', 'reports', repo, 1], {
    reports: [{ id: 1, report_name: '示例报告', repo_name: repo }], total: 1,
  })
  client.setQueryData(['contributor-board', 'roles', repo, 30], {
    developer_count: 2, reviewer_count: 1, total_pr: 12, total_code_lines: 24,
  })
  client.setQueryData(['contributor-board', 'ranking', { ...defaultRanking, repo }], {
    total: 1,
    rankings: [{
      rank: 1, login: 'example-author', score: 88, merged_pr_count: 12, pending_pr_count: 2,
      review_count: 4, approval_count: 1, code_additions: 22, code_deletions: 2, commit_count: 18,
    }],
  })
  const detail = id === 'detail'
  const path = detail ? contributorDetailPath('example-author', repo) : contributorPath(id, repo)
  try {
    return renderToStaticMarkup(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[path]}>
          {detail ? <Routes><Route path="/contributor-board/detail/:login" element={<ContributorDetailPage />} /></Routes>
            : <ContributorBoard view={view(id)} />}
        </MemoryRouter>
      </QueryClientProvider>,
    )
  } finally {
    client.clear()
  }
}

describe('贡献者分析子页面', () => {
  it('旧标签迁移到独立页面，保留仓库和其他参数，现有路径优先', () => {
    const entry = view('quadrant')
    expect(legacyContributorLocation(entry, repoSearch)).toBeNull()
    for (const tab of ['ranking', 'settings', 'sync', 'ai-report']) {
      expect(legacyContributorLocation(entry, repoSearch + '&tab=' + tab + '&keep=1')).toEqual({
        pathname: '/contributor-board/' + (tab === 'ai-report' ? 'reports' : tab),
        search: 'repo=example%2Frepo&keep=1',
      })
    }
    expect(legacyContributorLocation(entry, '?tab=other')?.pathname).toBe(entry.path)
    expect(legacyContributorLocation(view('reports'), '?tab=ranking')?.pathname).toBe(view('reports').path)
    expect(contributorDetailPath('example-author', repo)).toBe('/contributor-board/detail/example-author' + repoSearch)
  })

  it('仅有社区只读或独立操作权限时不加载完整分析页和个人详情', () => {
    for (const page of [...contributorViews.map(item => item.id), 'detail' as const]) {
      const html = render(page, ['contributor.summary', 'contributor.analyze', 'contributor.export'])
      if (page === 'quadrant') {
        expect(html).toContain('贡献分布筛选')
        expect(html).toContain('创建 PR 与开放 PR')
        expect(html).not.toContain('贡献分数')
      } else {
        expect(html).toContain('无权查看贡献者分析')
      }
      expect(html).not.toContain('生成新报告')
    }
  })

  it('贡献分布无数据时仅允许有同步权限的用户跳到同步页', () => {
    expect(render('quadrant', [read])).not.toContain('前往数据同步')
    expect(render('quadrant', [read, 'contributor.sync'])).toContain('/contributor-board/sync' + repoSearch)
  })

  it('分布指标与服务端实际纵轴一致，兼容出错评分，不能从评审比例推断协作质量', () => {
    const current = render('quadrant', [read])
    expect(current).toContain('贡献分数与评审占比')
    expect(current).toContain('高贡献 · 评审占比高')
    expect(current).not.toContain('高协作')
    const legacy = render('quadrant', [read], 'error_score')
    expect(legacy).toContain('高贡献 · 出错评分低')
    expect(legacy).not.toContain('评审占比')
    expect(legacy).not.toContain('低协作')
    const reversed = distributionAxis({
      y_axis_type: 'error_score', quad_y: 20,
      points: [{ quadrant: 'INCENTIVE', y_axis_type: 'error_score', y_value: 30 }],
    })
    expect(reversed.labels.INCENTIVE).toBe('高贡献 · 出错评分高')
    expect(reversed.labels.REPLACE).toBe('低贡献 · 出错评分低')
  })

  it('贡献分布展示中位数四象限口径提示，贡献排行展示固定分数阈值分层提示', () => {
    const quadrantHtml = render('quadrant', [read])
    expect(quadrantHtml).toContain('按当前全员分数与评审占比中位数动态划分四象限')

    const legacyQuadrantHtml = render('quadrant', [read], 'error_score')
    expect(legacyQuadrantHtml).toContain('按当前全员分数与出错评分中位数动态划分四象限')
    expect(legacyQuadrantHtml).not.toContain('评审占比')

    const communityQuadrantHtml = render('quadrant', ['contributor.summary'])
    expect(communityQuadrantHtml).not.toContain('按当前全员分数')

    const rankingHtml = render('ranking', [read])
    expect(rankingHtml).toContain('按绝对分数阈值划分：核心≥40、参与≥25或近90天活跃≥15天、成长≥15、其余观察')
  })

  it('贡献排行的个人详情保留仓库，按权限显示 CSV，避免链接到其他仓库的 PR', () => {
    const html = render('ranking', [read, 'pr.read'])
    expect(html).toContain('累计合并 PR')
    expect(html.indexOf('贡献分层')).toBeLessThan(html.indexOf('公司</th>'))
    expect(html.indexOf('评审数')).toBeLessThan(html.indexOf('工号</th>'))
    expect(html).toContain('/contributor-board/detail/example-author' + repoSearch)
    expect(html).not.toContain('/pr-pipeline/list')
    expect(html).not.toContain('导出 CSV')
    expect(render('ranking', [read, 'contributor.export'])).toContain('导出 CSV')
  })

  it('报告查看、生成、导出、分享独立授权', () => {
    const html = render('reports', [read])
    expect(html).toContain('示例报告')
    expect(html).not.toContain('生成新报告')
    expect(html).not.toContain('导出综合 PDF')
    expect(html).not.toContain('分享')
    expect(html).not.toContain('当前权重')
    expect(render('reports', [read, 'contributor.analyze'])).toContain('生成新报告')
    expect(render('reports', [read, 'contributor.export'])).toContain('导出综合 PDF')
    expect(render('reports', [read, 'contributor.share'])).toContain('分享')
  })

  it('默认查看同步记录，只读用户没有手动同步和定时设置入口', () => {
    const html = render('sync', [read])
    expect(html).toContain('同步记录')
    expect(html).not.toContain('手动同步')
    expect(html).not.toContain('定时设置')
    expect(render('sync', [read, 'contributor.sync'])).toContain('手动同步')
    expect(render('sync', [read, 'contributor.edit'])).toContain('定时设置')
  })

  it('更改筛选回到第一页，导出与分页共用同一排序、时间和仓库范围', () => {
    const filters = changeRanking({ ...defaultRanking, page: 8 }, {
      repo, days: 90, search: 'example', tier: 'INCENTIVE',
      sort: [{ field: 'review_count', order: 'asc' }, { field: 'score', order: 'desc' }],
    })
    expect(filters.page).toBe(1)
    const next = changeRanking(filters, { page: 3 })
    expect(rankingRequest(next)).toEqual({
      repo_name: repo, days: 90, search: 'example', quadrant: 'INCENTIVE',
      sort_by: 'review_count', sort_order: 'asc', sort_rules: filters.sort, offset: 40,
    })
    expect(rankingRequest(next, 200)).toEqual({ ...rankingRequest(next), offset: 200 })
  })

  it('无任务和所有终态都停止轮询，提交取消后等到实际结束', () => {
    expect(syncPollInterval()).toBe(false)
    for (const status of ['completed', 'partial', 'cancelled', 'failed']) {
      expect(isSyncActive(status)).toBe(false)
      expect(syncPollInterval({ status, progress_percent: 90 })).toBe(false)
    }
    for (const status of ['pending', 'running', 'cancelling']) {
      expect(syncPollInterval({ status, progress_percent: 30 })).toBe(5_000)
    }
  })

  it('补录重试保留原仓库和日期，缺少仓库游标的定时任务不能重试为全量重建', () => {
    const scope = { repo_name: repo, since_date: '2025-02-01', until_date: '2025-02-14' }
    expect(syncRetryRequest({ ...scope, sync_type: 'daily_backfill' })).toEqual({ action: 'backfill', params: scope })
    expect(syncRetryRequest({ ...scope, sync_type: 'incremental' })).toEqual({
      action: 'sync',
      params: { repoName: repo, sinceDate: scope.since_date, untilDate: scope.until_date, fullResync: false },
    })
    expect(syncRetryRequest({ ...scope, sync_type: 'incremental', since_date: null, until_date: null })).toBeNull()
    expect(syncRetryRequest({ ...scope, sync_type: 'range', until_date: null })).toBeNull()
    expect(syncRetryRequest({ ...scope, sync_type: 'full', since_date: null, until_date: null })?.params)
      .toMatchObject({ repoName: repo, fullResync: true })
  })
})
