import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import { expect, it } from 'vitest'
import pages from '../communityPages.json'
import NightlyCasesPanel from '../components/NightlyCasesPanel'
import WorkflowStatusPanel from '../components/WorkflowStatusPanel'
import { contributorViews } from '../utils/contributorViews'
import { prPipelineViews } from '../utils/prPipelineViews'
import CIDailyComprehensiveReport from './CIDailyComprehensiveReport'
import CodeMetricsBoard from './CodeMetricsBoard'
import ContributorBoard from './ContributorBoard'
import DailyPipelineCases from './daily-pipeline/cases'
import IssueBoard from './IssueBoard'
import Models from './Models'
import PRPipelineBoard from './PRPipelineBoard'
import TestObservabilityDashboard from './TestObservabilityDashboard'
import UpstreamTest from './UpstreamTest'

type Path = keyof typeof pages
const boards = {
  '/pr-pipeline': {
    element: <PRPipelineBoard view={prPipelineViews[0]} />, marker: '流水线',
    row: { pr_number: 123, title: 'Demo change', base_branch: 'main', author: 'demo', state: 'open',
      pipeline_stage: 'reviewing', ci_status: 'success', is_draft: false, updated_at: '2026-01-01T00:00:00Z' },
  },
  '/ci/daily-report': {
    element: <CIDailyComprehensiveReport />, marker: '近 7 天',
    row: { date: '2026-01-01', workflow_name: 'Nightly-demo', branch: 'main', category: 'PR', total: 8,
      completed: 7, success: 6, failure: 1, cancelled: 0 },
  },
  '/ci/workflow-status': {
    element: <WorkflowStatusPanel />, marker: 'Nightly-demo',
    row: { run_id: 123, workflow_name: 'Nightly-demo', display_name: 'Nightly-demo', category: 'PR',
      branch: 'main', pr_number: 45, hardware: 'Demo', status: 'completed', conclusion: 'failure',
      duration_seconds: 0, created_at: '2026-01-01T00:00:00Z', cases: { total: 12, success: 11,
      failure: 1, in_progress: 0, skipped: 0 }, html_url: 'https://example.invalid', pr_url: 'https://example.invalid' },
  },
  '/ci/nightly-cases': {
    element: <NightlyCasesPanel />, marker: 'Example-nightly',
    row: { name: 'Example-nightly', branch: 'main', hardware: 'A3', section: 'single_node', node_size: 1 },
  },
  '/daily-pipeline/cases': {
    element: <DailyPipelineCases />, marker: 'Example-daily',
    row: { name: 'Example-daily', branch: 'main', hardware: 'A3', test_type: 'E2E', enabled: true,
      success_count: 2, failure_count: 1 },
  },
  '/contributor-board': {
    element: <ContributorBoard view={contributorViews[0]} />, marker: '贡献分布筛选',
    row: { author: 'demo', pr_count: 4, merged_count: 3, open_count: 1 },
  },
  '/test-board': {
    element: <TestObservabilityDashboard />, marker: '通过率',
    row: { snapshot_date: '2026-01-01', suite_name: 'Example-suite', test_type: 'E2E', hardware: 'A3',
      card_count: 1, total_cases: 10, passed_cases: 8, failed_cases: 1, skipped_cases: 1, pass_rate: null,
      health_score: null, flaky_cases: null },
  },
  '/models': {
    element: <Models />, marker: 'Example-model',
    row: { model_name: 'Example-model', series: 'demo', status: 'success', accuracy: 0.9512, throughput: 188,
      first_token_latency: 5, created_at: '2026-01-01T00:00:00Z' },
  },
  '/upstream-test': {
    element: <UpstreamTest />, marker: 'demo-version',
    row: { scope: 'version', version_name: 'demo-version', total: 40, passed: 30, failed: 6, skipped: 4,
      unknown: 0, fetched_at: '2026-01-01T00:00:00Z' },
  },
  '/issue-board': {
    element: <IssueBoard />, marker: 'Example-issue',
    row: { number: 123, title: 'Example-issue', author: 'demo', state: 'open', comments: 2, updated_at: '2026-01-01T00:00:00Z' },
  },
  '/code-metrics': {
    element: <CodeMetricsBoard />, marker: '2.31%',
    row: { snapshot_date: '2026-01-01', branch: 'main', total_loc: 900, total_files: 12, total_functions: 56,
      dup_ratio: 2.31, health_score: 88, cc_per_method: 2 },
  },
} satisfies Record<Path, { element: ReactNode; marker: string; row: Record<string, unknown> }>

function render(path: Path) {
  const page = pages[path]
  const { element, row } = boards[path]
  const client = new QueryClient()
  client.setQueryData(['current-user'], { is_active: true, permissions: [page.permission] })
  const item = { ...row, internal: 'private-field', github_url: 'https://example.invalid' }
  const seed = (queryKey: string[], initialData: unknown) => {
    client.setQueryDefaults(queryKey, { initialData })
  }
  switch (path) {
    case '/pr-pipeline':
      seed(['pr-pipeline-branches'], { branches: ['main'], legacy: false })
      seed(['pr-pipeline-work-queue'], {
        open_count: 1, draft_count: 0, total: 1, matched: 1,
        items: [{ ...item, reasons: ['reviewing'], created_at: '2026-01-01T00:00:00Z' }],
        counts: { first_review: 0, changes: 0, ci_failed: 0, reviewing: 1, ci_running: 0, verify: 0, ci_unknown: 0 },
      })
      seed(['pr-pipeline-activity'], { created: 12, merged: 8, closed: 1 })
      break
    case '/ci/workflow-status': {
      const result = { items: [item], total: 1, page: 1, page_size: 20, branches: ['main'] }
      seed(['public-workflow-status'], result)
      seed(['ci-workflow-status'], { ...result, items: [{ ...item, display_name: 'private-field' }] })
      break
    }
    case '/ci/daily-report':
      seed(['public-ci-report'], {
        summary: { total_runs: 8, passed_runs: 6, failed_runs: 1, success_rate: 75, case_pass_rate: 80,
          total_failed: 1, hardware_breakdown: [], branch_breakdown: [], workflow_by_category: {}, failure_by_category: {} },
        case_stats: { total: 10, passed: 8, pass_rate: 80 }, trends: [], case_ranking: [],
        filter_options: { hardwares: [], branches: [] },
      })
      break
    case '/ci/nightly-cases':
      seed(['public-nightly-cases'], { branch: 'main', branches: ['main'], items: [{ ...item, key: 'x', size: 1 }], total: 1, coverage_options: [] })
      break
    case '/daily-pipeline/cases':
      seed(['daily-pipeline', 'cases', 'public-page'], {
        items: [{ ...item, id: 1, tags: [] }], total: 1, filter_options: { hardware: [], test_type: [], tags: [], status: [] },
      })
      break
    case '/contributor-board':
      seed(['public-contributors'], { quadrant_counts: { INCENTIVE: 15 }, y_axis_type: 'review_ratio', activity: [item] })
      break
    case '/test-board':
      seed(['public-test-overview'], {
        health_score: { overall: 80 }, total_cases: 10, pass_rate_7d: .8, health_trend: [], pass_rate_trend: [],
        result_distribution: { passed: 8 }, suite_distribution: {}, flaky_case_count: 0, attention_case_count: 0, stale_case_count: 0,
      })
      seed(['public-test-suites'], [item])
      break
    case '/models':
      seed(['public-models'], [{ id: 1, ...item, status: 'active', result: item }])
      break
    case '/upstream-test':
      seed(['public-upstream-overview'], { available: true, version: { name: 'demo-version', summary: item }, weekly: { summary: item } })
      break
    case '/issue-board':
      seed(['public-issues', 'overview'], {
        available: true, repository: 'vllm-project/vllm-ascend', totals: { open: 1, closed: 0 },
        trend: [], labels: [], period: { created: 1, closed: 0 },
      })
      seed(['public-issues', 'issues'], { items: [{ ...item, labels: [], assignees: [], html_url: 'https://github.com/vllm-project/vllm-ascend/issues/123' }], total: 1 })
      break
    case '/code-metrics':
      seed(['public-code-overview'], { has_data: true, metrics: item, health_score: 88, health_scores: {}, language_loc: {} })
      seed(['public-code-derived'], { pr_count: 23, total_additions: 123, total_deletions: 22, size_distribution: {}, type_distribution: {} })
      seed(['public-code-trends'], [])
      break
  }
  try {
    return renderToStaticMarkup(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[path]}>{element}</MemoryRouter>
      </QueryClientProvider>,
    )
  } finally {
    client.clear()
  }
}

it.each(Object.keys(pages) as Path[])('renders the business view at %s without privileged actions', path => {
  const html = render(path)
  expect(html).toContain(boards[path].marker)
  // “删除行数”是代码变更统计；仅排除该指标的标题，删除按钮仍必须不可见。
  const content = html.replace('<div class="ant-statistic-title">删除行数</div>', '')
  expect(content).not.toMatch(/private-field|搜索当前结果|重跑|导出|分配|立即同步|关注配置|删除|编辑|生成新报告/)
})

it('links to public GitHub IDs only, never to internal detail pages or server supplied URLs', () => {
  const html = render('/ci/workflow-status')
  expect(html).toContain('https://github.com/vllm-project/vllm-ascend/actions/runs/123')
  expect(html).toContain('https://github.com/vllm-project/vllm-ascend/pull/45')
  expect(html).toContain('0 秒')
  expect(html).toContain('失败')
  expect(html).toContain('2026-01-01 08:00')
  expect(html).not.toMatch(/example\.invalid|\/ci\/runs\//)
})

it('distinguishes ratios from percentage points and preserves nulls', () => {
  expect(render('/models')).toContain('95.12%')
  expect(render('/code-metrics')).toContain('2.31%')
  expect(render('/code-metrics')).toContain('PR 总数')
  expect(render('/code-metrics')).toContain('删除行数')
  expect(render('/test-board')).not.toContain('0.00%')
})
