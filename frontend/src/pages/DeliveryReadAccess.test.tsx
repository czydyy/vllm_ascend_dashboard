import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import { expect, it, vi } from 'vitest'
import WorkflowRuleEditorPage from '../components/WorkflowRuleEditorPage'
import WorkflowStatusConfig from '../components/WorkflowStatusConfig'
import WorkflowStatusPanel from '../components/WorkflowStatusPanel'
import * as ciQueries from '../hooks/useCI'
import { WORKFLOW_WATCH_CONFIG_QUERY_KEY } from '../utils/workflowStatusConfig'
import CIDailyComprehensiveReport from './CIDailyComprehensiveReport'
import ProjectBoardConfig from './ProjectBoardConfig'
import RunnerMonitoring from './RunnerMonitoring'
import JobsTab from './runner-monitoring/JobsTab'
import { ClusterLink } from './runner-monitoring/shared'

function render(page: ReactNode, permissions: string[], path = '/', seed?: (client: QueryClient) => void) {
  const client = new QueryClient({ defaultOptions: { queries: { refetchOnMount: false } } })
  client.setQueryData(['current-user'], { is_active: true, permissions })
  client.setQueryData(WORKFLOW_WATCH_CONFIG_QUERY_KEY, { rules: [] })
  client.setQueryData(['runner-data-quality'], { cluster_health: [] })
  seed?.(client)
  try {
    return renderToStaticMarkup(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[path]}>{page}</MemoryRouter>
      </QueryClientProvider>,
    )
  } finally {
    client.clear()
  }
}

it('shows CI settings and rules with page access alone, but not the model or save action', () => {
  const html = render(<WorkflowStatusConfig />, ['ci.config.read'], '/ci/config?tab=agent')
  expect(html).toContain('Workflow 规则')
  expect(html).toContain('采集频率')
  expect(html).not.toContain('分析模型')
  expect(html).not.toContain('type="submit"')
  expect(render(<WorkflowStatusConfig />, ['ci.config.read', 'ci.config.watch'])).toContain('type="submit"')
})

it('requires both watch config and edit permission for the rule editor', () => {
  const page = <WorkflowRuleEditorPage />
  const denied = '无权编辑 Workflow 规则'
  expect(render(page, ['ci.config.read', 'ci.config.watch'])).toContain(denied)
  expect(render(page, ['ci.config.read', 'ci.config.edit'])).toContain(denied)
  expect(render(page, ['ci.config.read', 'ci.config.watch', 'ci.config.edit'])).not.toContain(denied)
})

it('keeps matrix editing and force merge records independent of project settings access', () => {
  const page = <ProjectBoardConfig />
  const base = ['config.project.read']
  const html = render(page, base)
  expect(html).toContain('模型支持矩阵')
  expect(html).not.toContain('添加模型')
  expect(html).not.toContain('强行合入记录')
  expect(render(page, [...base, 'project.matrix'])).toContain('添加模型')
  expect(render(page, [...base, 'project.merge_history'])).toContain('强行合入记录')
})

it('keeps Runner collection readable without implicit capture, sample download or topology access', () => {
  const collection = (...permissions: string[]) =>
    render(<RunnerMonitoring />, ['runner.read', ...permissions], '/runners?tab=collection')
  const html = collection()
  expect(html).toContain('采集机制')
  expect(html).not.toContain('立即采集')
  expect(html).not.toContain('导出诊断样例')
  expect(html).not.toContain('资源拓扑')
  expect(collection('runner.capture')).toContain('立即采集')
  expect(collection('runner.sample')).toContain('导出诊断样例')
  expect(collection('resource.read')).toContain('资源拓扑')
})

it('does not link a Runner-only reader to other modules', () => {
  const links = <ClusterLink cluster="cluster-a" />
  expect(render(links, ['runner.read'])).toBe('cluster-a')
  expect(render(links, ['runner.read', 'resource.read'])).toContain('tab=inventory')
  expect(render(links, ['runner.read', 'ci.workflow.read'])).toBe('cluster-a')
})

it('keeps the upstream Runner job link without reviving a cached detail URL', () => {
  const html = render(<JobsTab active initialFilters={{}} />, ['runner.read', 'ci.workflow.read'], '/runners', client => {
    client.setQueryData(['runner-jobs-feed', { status: 'queued', limit: 200 }], [{
      job_id: 42, job_name: 'Example', status: 'queued', job_url: 'https://example.invalid/jobs/42',
      detail_url: '/ci/jobs/42', labels: [],
    }])
  })
  expect(html).toContain('https://example.invalid/jobs/42')
  expect(html).not.toContain('/ci/jobs/42')
})

it('falls back from a saved Workflow trend without requesting run data for a report-only reader', () => {
  const workflowQuery = vi.spyOn(ciQueries, 'useWorkflowStatusRuns')
  vi.stubGlobal('window', { localStorage: { getItem: (key: string) => key === 'ci-report-trend-mode' ? 'duration' : null } })
  const report = (...permissions: string[]) => render(
    <CIDailyComprehensiveReport />, ['ci.report.read', ...permissions], '/ci/daily-report',
    client => client.setQueryDefaults(['ci-comprehensive-report'], { initialData: {} }),
  )
  try {
    const html = report()
    expect(workflowQuery).toHaveBeenLastCalledWith(expect.anything(), false)
    expect(html).toContain('失败与 CI 归因')
    expect(html).not.toContain('Workflow 运行情况')
    expect(report('ci.workflow.read')).toContain('Workflow 运行情况')
    expect(workflowQuery).toHaveBeenLastCalledWith(expect.anything(), true)
  } finally {
    workflowQuery.mockRestore()
    vi.unstubAllGlobals()
  }
})

it('ignores cached legacy job data and retired grants on the Workflow status page', () => {
  const detail = (...permissions: string[]) => render(
    <WorkflowStatusPanel />,
    ['ci.workflow.read', ...permissions], '/ci/workflow-status', client => {
      const job = { workflow_name: 'Nightly', job_name: 'Example', job_id: 42, run_id: 23, status: 'completed', conclusion: 'failure' }
      client.setQueryData(['ci-run-detail', 23], { workflow_name: 'Nightly', run_id: 23, status: 'completed' })
      client.setQueryData(['ci-jobs', 23], [job])
      client.setQueryData(['job-runs', 'Nightly', 'Example', 7], [job])
      client.setQueryData(['inline-job-history', 'Nightly', 'Example'], [job])
      client.setQueryData(['job-owners', { workflow_name: 'Nightly' }], [{ ...job, owner: 'cached-owner', display_name: 'cached-alias', email: 'cached-contact@example.invalid' }])
      client.setQueryData(['failure-analysis-list', { days_back: 30, workflow_name: 'Nightly' }], {
        items: [{ job_id: 42, analysis_status: 'completed', root_cause_summary: 'cached-report' }],
      })
    },
  )
  for (const html of [detail(), detail('config.ci.read', 'ci.config.read'), detail('ci.workflow.owners', 'ci.failure.report', 'ci.workflow.log')]) {
    expect(html).toContain('列表视图')
    expect(html).toContain('分支聚合')
    expect(html).not.toMatch(/cached-|日志根因摘要|责任人|Job 运行历史/)
  }
})
