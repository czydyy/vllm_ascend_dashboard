import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import dayjs from 'dayjs'
import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import { expect, it } from 'vitest'
import type { ModelLatestResult, WorkflowLatestResult } from '../services/dashboard'
import { formatTimezone } from '../utils/timezone'
import Dashboard from './Dashboard'

const allPermissions = [
  'home.read', 'project.read', 'model.read', 'ci.workflow.read', 'ci.report.read',
  'diagnosis.read', 'pr.read', 'system.status',
]

function renderOverview(workflows: WorkflowLatestResult[], models: ModelLatestResult[] = [], permissions = allPermissions,
  pulls = { total: 200, open_count: 27 }) {
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } })
  client.setQueryData(['current-user'], { is_active: true, permissions })
  client.setQueryData(['community', 'ci-workflows'], [{ conclusion: 'success' }, { conclusion: 'failure' }])
  client.setQueryData(['community', 'models'], [{ status: 'success' }])
  client.setQueryData(['workflow-latest-results'], workflows)
  client.setQueryData(['models-latest-results'], models)
  client.setQueryData(['system-status'], {
    database: { connected: true }, scheduler: { running: false },
    timestamp: '2026-12-20T04:00:00Z',
  })
  client.setQueryData(['overview', 'workflows'], [{
    workflow_name: 'Public-CI', hardware: 'A3',
    latest_run: { run_id: 42, status: 'completed', conclusion: 'failure', duration_seconds: 75 },
  }])
  client.setQueryData(['overview', 'models'], [{
    model_id: 7, model_name: 'Public-Model', report_id: 2, status: 'success', accuracy: 0.97,
  }])
  client.setQueryData(['overview', 'status'], {
    database: { connected: true }, scheduler: { running: true, tasks: { ci_sync: { next_sync: null } } },
    timestamp: '2026-12-20T04:00:00Z',
  })
  client.setQueryData(['community', 'pull-requests'], [{ state: 'open' }])
  client.setQueryData(['overview', 'pull-requests'], pulls)
  const date = formatTimezone(dayjs().subtract(1, 'day'), 'YYYY-MM-DD')
  for (const project of ['ascend', 'vllm']) {
    client.setQueryData(['overview', 'activity', project, date], {
      date, counts: { prs: 59, issues: 58, commits: 57 }, has_data: true,
    })
    client.setQueryData(['daily-data', project, date], {
      counts: { prs: 9, issues: 8, commits: 17 }, has_data: true,
    })
  }
  try {
    return renderToStaticMarkup(
      <MemoryRouter><QueryClientProvider client={client}><Dashboard /></QueryClientProvider></MemoryRouter>,
    )
  } finally {
    client.clear()
  }
}

it('shows the operational dashboard at /, without treating missing results as success or failure', () => {
  const html = renderOverview([{ workflow_name: 'Nightly-A3', hardware: 'A3', latest_run: null }])
  expect(html).toContain('社区运营总览')
  expect(html).toContain('href="/?view=shortcuts"')
  expect(html).not.toContain('全部模块速览')
  expect(html).toContain('已启用 1 个 Workflow')
  expect(html).toContain('暂无运行记录')
  expect(html).not.toContain('>Nightly-A3</a>')
  expect(html).toContain('暂无模型数据')
  expect(html).not.toContain('0%')
  expect(html).not.toContain('暂无失败或阻塞')
  expect(html).not.toContain('href="/ci/runs/')
  expect(html).not.toContain('核心服务正常')
})

it('distinguishes configured models without reports from failed validations', () => {
  const html = renderOverview([], [{
    model_id: 7, model_name: 'Unverified', series: null, report_id: null, status: null,
    accuracy: null, throughput: null, first_token_latency: null, created_at: null, github_html_url: null,
  }])
  expect(html).toContain('已配置 1 个模型，暂无报告')
  expect(html).toContain('href="/models/7"')
  expect(html).not.toContain('最新验证成功的模型')
})

it('links workflow names to the status view and keeps individual runs on GitHub', () => {
  const html = renderOverview(['success', 'timed_out', null, 'cancelled'].map((conclusion, i) => ({
    workflow_name: 'Nightly-' + i, hardware: 'A3',
    latest_run: {
      run_id: 100 + i, conclusion, status: conclusion ? 'completed' : 'in_progress',
      started_at: '2026-12-20T04:00:00Z', duration_seconds: 125,
      github_html_url: 'https://github.com/example/repo/actions/runs/' + (100 + i),
    },
  })), [{
    model_id: 42, model_name: 'Model A', series: 'A', report_id: 7, status: 'success',
    accuracy: 0.9525, throughput: 0, first_token_latency: 41, created_at: null, github_html_url: null,
  }])
  expect(html).toContain('25%')
  expect(html).toContain('1 个交付风险需要处理')
  expect(html).toContain('进行中')
  expect(html).toContain('12-20 12:00')
  expect(html).toContain('95.25%')
  expect(html).toContain('0.00 tok/s')
  expect(html).toContain('41.00 ms')
  for (const i of [0, 1, 2, 3]) {
    expect(html).toMatch(new RegExp('<a [^>]*href="/ci/workflow-status"[^>]*>Nightly-' + i + '</a>'))
    expect(html).toContain('href="https://github.com/example/repo/actions/runs/' + (100 + i) + '"')
  }
  expect(html).not.toContain('href="/ci/runs/')
  for (const path of ['/ci/daily-report', '/models/42', '/github-activity/ascend', '/github-activity/vllm']) {
    expect(html).toContain('href="' + path + '"')
  }
  expect(html).toContain('共 4 项')
  expect(html).toContain('通过 1')
  expect(html).toContain('异常 1')
  expect(html).toContain('共 1 个')
  expect(html).toContain('>17<')
  expect(html).toMatch(/<time dateTime="\d{4}-\d\d-\d\d">/)
  expect(html).toContain('快捷工作台')
  expect(html).toContain('ws-page-header')
  expect(html).toContain('ws-kpi-band')
  expect(html).toContain('href="/pr-pipeline"')
  expect(html).not.toContain('快速搜索')
  expect(html).not.toContain('Ctrl K')
})

it('uses the overview projection for a summary-only destination, never its cached full results', () => {
  const html = renderOverview([{ workflow_name: 'Restricted-CI', hardware: 'A3', latest_run: null }],
    [], ['home.read', 'ci.workflow.summary'])
  expect(html).toContain('Public-CI')
  expect(html).toContain('Public-Model')
  expect(html).toMatch(/<a [^>]*href="\/ci\/workflow-status"[^>]*>Public-CI<\/a>/)
  expect(html).not.toMatch(/Restricted-CI|最近运行 · 共|href="\/models|\/ci\/runs\//)
})

it('shows the full overview without opening reports, details or privileged cached data', () => {
  const html = renderOverview([{ workflow_name: 'Restricted-CI', hardware: 'A3', latest_run: null }], [],
    ['home.read', 'ci.workflow.summary', 'model.summary', 'pr.summary', 'project.summary'])
  for (const fragment of ['核心服务正常', 'CI 健康度', 'Public-CI', '1 个交付风险', '模型最新结果',
    'Public-Model', '97.00%', '社区项目动态', 'vLLM Ascend', '>59<', '开放的 PR',
    'href="/ci/workflow-status"', 'href="/models"', 'href="/pr-pipeline"']) {
    expect(html).toContain(fragment)
  }
  expect(html).not.toMatch(/Restricted-CI|调度已暂停|最近运行 · 共|综合报告|开始诊断|\/ci\/runs\/|\/models\/7|\/github-activity\//)
})

it('keeps overview metrics independent of access to destination pages', () => {
  const rights = ['home.read']
  const html = renderOverview([], [], rights)
  expect(html).toContain('Public-CI')
  expect(html).toContain('Public-Model')
  expect(html).toContain('核心服务正常')
  expect(html).toContain('>59<')
  expect(html).not.toMatch(/调度已暂停|开始诊断|综合报告|>17</)
  expect(html).toContain('开放的 PR')
  expect(html).toContain('>27<')
  expect(html).toContain('最近更新 · 共 200 条')
  expect(html).not.toMatch(/href="\/(ci|models|pr-pipeline|github-activity)/)
  expect(renderOverview([], [], [...rights, 'ci.report.summary'])).toContain('href="/ci/daily-report"')
  const combined = renderOverview([], [], [...rights, 'ci.workflow.read'])
  expect(combined).not.toContain('Public-CI')
  expect(combined).toContain('Public-Model')
})

it('distinguishes an empty PR sample from a sample with zero open PRs', () => {
  const empty = renderOverview([], [], ['home.read'], { total: 0, open_count: 0 })
  expect(empty).toMatch(/开放的 PR[\s\S]*?>—<\/strong>[\s\S]*?暂无数据/)
  const closed = renderOverview([], [], ['home.read'], { total: 45, open_count: 0 })
  expect(closed).toMatch(/开放的 PR[\s\S]*?>0<\/strong>[\s\S]*?最近更新 · 共 45 条/)
})

it.each([
  { rights: [] },
  { rights: ['home.metrics'] },
  { rights: ['ci.workflow.read', 'model.summary', 'pr.summary', 'system.status', 'project.read'] },
])('does not render cached results without home.read ($rights)', ({ rights }) => {
  const html = renderOverview([{ workflow_name: 'Restricted-CI', hardware: 'A3', latest_run: null }], [{
    model_id: 7, model_name: 'Restricted-Model', series: null, report_id: null, status: null,
    accuracy: null, throughput: null, first_token_latency: null, created_at: null, github_html_url: null,
  }], rights)
  expect(html).toContain('当前账号暂无可展示的看板数据')
  for (const fragment of ['Public-CI', 'Public-Model', 'Restricted-CI', 'Restricted-Model', '调度已暂停',
    '社区项目动态', '开放的 PR', '核心服务正常', '/github-activity/', '/ci/', '/models/']) {
    expect(html).not.toContain(fragment)
  }
})
