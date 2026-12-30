import { describe, expect, it, vi } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import {
  buildBranchFilterOptions,
  normalizeSelectedBranches,
  parseUrlBranches,
  serializeUrlBranches,
} from './workflowBranchFilter'
import WorkflowStatusPanel from './WorkflowStatusPanel'
import WorkflowBranchCardsView from './WorkflowBranchCardsView'
import * as useCIHooks from '../hooks/useCI'
import { usePermissions } from '../hooks/usePermissions'

vi.mock('../hooks/usePermissions', () => ({ usePermissions: vi.fn() }))

describe('workflowBranchFilter helpers', () => {
  it('parses, normalizes, and serializes branch filters consistently', () => {
    expect(parseUrlBranches(null)).toEqual([])
    expect(parseUrlBranches('')).toEqual([])
    expect(parseUrlBranches(' main , presmoke-cann-latest , MAIN , ')).toEqual([
      'main',
      'presmoke-cann-latest',
    ])
    expect(parseUrlBranches('main,all')).toEqual([])

    expect(normalizeSelectedBranches(['releases/v0.34.0', 'RELEASES/V0.34.0', 'presmoke-main'])).toEqual([
      'releases/v0.34.0',
      'presmoke-main',
    ])
    expect(serializeUrlBranches(['main', 'presmoke-main'])).toBe('main,presmoke-main')
    expect(serializeUrlBranches([])).toBeNull()
  })

  it('merges backend available branches with selected branches without duplicates', () => {
    const options = buildBranchFilterOptions(
      ['main', 'releases/v0.34.0', 'presmoke-cann-latest'],
      ['MAIN', 'presmoke-main'],
    )
    expect(options).toEqual([
      { label: 'main', value: 'main' },
      { label: 'releases/v0.34.0', value: 'releases/v0.34.0' },
      { label: 'presmoke-cann-latest', value: 'presmoke-cann-latest' },
      { label: 'presmoke-main', value: 'presmoke-main' },
    ])
  })
})

describe('WorkflowStatusPanel branch filter rendering', () => {
  it('renders branch filter in list view and passes URL branch parameter to runs hook', () => {
    vi.mocked(usePermissions).mockReturnValue(() => true)
    const runsSpy = vi.spyOn(useCIHooks, 'useWorkflowStatusRuns')
    const client = new QueryClient()
    const html = renderToStaticMarkup(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/ci/workflow-status?branch=presmoke-cann-latest,presmoke-main']}>
          <WorkflowStatusPanel />
        </MemoryRouter>
      </QueryClientProvider>,
    )

    expect(html).toContain('分支筛选')
    expect(html).toContain('分类筛选')
    expect(html).toContain('ci-wf-branch-select')
    expect(runsSpy).toHaveBeenCalledWith(
      expect.objectContaining({
        branch: 'presmoke-cann-latest,presmoke-main',
      }),
      true,
    )
    runsSpy.mockRestore()
  })

  it('renders branch filter in branch-cards view and passes URL branch parameter to branch-cards hook', () => {
    vi.mocked(usePermissions).mockReturnValue(() => true)
    const cardsSpy = vi.spyOn(useCIHooks, 'useWorkflowStatusBranchCards')
    const client = new QueryClient()
    const html = renderToStaticMarkup(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/ci/workflow-status?view=branch&branch=main']}>
          <WorkflowStatusPanel />
        </MemoryRouter>
      </QueryClientProvider>,
    )

    expect(html).toContain('分支筛选')
    expect(html).toContain('聚合范围')
    expect(cardsSpy).toHaveBeenCalledWith(
      expect.objectContaining({
        branch: 'main',
      }),
      true,
    )
    cardsSpy.mockRestore()
  })

  it('shows clear-branch-filter action when branch-cards view has no matching branches', () => {
    vi.mocked(usePermissions).mockReturnValue(() => true)
    const client = new QueryClient()
    const html = renderToStaticMarkup(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <WorkflowBranchCardsView
            data={{
              cards: [],
              branches: ['main', 'releases/v0.34.0'],
              aggregation_rule_count: 2,
              total_branches: 0,
              total_workflows: 0,
              total_runs: 0,
            }}
            loading={false}
            canOperateActions={false}
            refreshingRunId={null}
            rerunningRunId={null}
            hasDateFilter={false}
            hasBranchFilter
            onClearDateFilter={() => undefined}
            onClearBranchFilter={() => undefined}
            onRefreshRun={() => undefined}
            onRerunFailedJobs={() => undefined}
          />
        </MemoryRouter>
      </QueryClientProvider>,
    )

    expect(html).toContain('当前分支筛选下暂无符合聚合规则的运行记录')
    expect(html).toContain('清空分支筛选')
  })
})
