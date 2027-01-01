import { readFileSync } from 'node:fs'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import * as prHooks from '../hooks/usePRPipeline'
import type { PRWorkQueue, PRWorkQueueParams } from '../services/prPipeline'
import { DeliveryOverview, WorkBoard } from './PRWorkQueue'

const baseQueue: PRWorkQueue = {
  open_count: 1132,
  draft_count: 12,
  total: 1120,
  matched: 1120,
  counts: {
    first_review: 100,
    reviewing: 400,
    changes: 80,
    ci_failed: 320,
    ci_running: 40,
    ci_unknown: 0,
    conflict: 35,
    verify: 150,
  },
  items: [
    {
      pr_number: 16335,
      title: '[Ops][Feature] Demo MRoPE inline calculation',
      author: 'demo-author',
      base_branch: 'main',
      created_at: '2026-08-20T10:00:00Z',
      updated_at: '2026-08-30T10:00:00Z',
      has_conflict: true,
      reasons: ['reviewing', 'conflict'],
    },
    {
      pr_number: 16336,
      title: '[Fix] Resolve merge conflict on scheduler queue',
      author: 'demo-contributor',
      base_branch: 'releases/v0.35.0rc',
      created_at: '2026-08-21T08:00:00Z',
      updated_at: '2026-08-29T12:00:00Z',
      has_conflict: true,
      reasons: ['ci_failed'],
    },
  ],
}

afterEach(() => {
  vi.restoreAllMocks()
})

function renderWorkBoard(
  url = '/pr-pipeline/kanban',
  {
    permissions = ['pr.read'],
    queue = baseQueue,
    branches = ['main', 'releases/v0.35.0rc'],
    scopeBranches,
  }: {
    permissions?: string[]
    queue?: PRWorkQueue
    branches?: string[]
    scopeBranches?: string[]
  } = {},
) {
  const client = new QueryClient()
  client.setQueryData(['current-user'], { is_active: true, permissions })
  client.setQueryDefaults(['pr-pipeline-work-queue'], { initialData: queue })
  const spy = vi.spyOn(prHooks, 'usePRWorkQueue')
  try {
    const html = renderToStaticMarkup(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[url]}>
          <WorkBoard
            scope={{ all_time: true, base_branch: scopeBranches }}
            branches={branches}
            onBranchesChange={() => {}}
          />
        </MemoryRouter>
      </QueryClientProvider>,
    )
    return { html, calledParams: spy.mock.calls.map(([params]) => params as PRWorkQueueParams) }
  } finally {
    client.clear()
  }
}

describe('PR 待办看板（WorkBoard）与样式规范', () => {
  it('uses valid non-nested :has() viewport selectors and obeys design spec red lines', () => {
    const boardCss = readFileSync(new URL('./PRPipelineBoard.css', import.meta.url), 'utf8')
    expect(boardCss).toContain('.app-content:has(> .pr-board--kanban > .pr-work-board-card)')
    expect(boardCss).not.toMatch(/:has\([^)]*:has\(/)
    expect(boardCss).not.toMatch(/#[0-9a-fA-F]{3,8}\b/)
    expect(boardCss).not.toContain('backdrop-filter')
    expect(boardCss).not.toContain('transition: all')
    expect(boardCss).not.toContain('color-mix(in srgb')
    expect(boardCss).not.toMatch(/\.ant-btn[^}]*!important/)
    expect(boardCss).toContain('.pr-stage-total-pill')
    expect(boardCss).toContain('.pr-inline-link')
    expect(boardCss).not.toMatch(/\.pr-(?:mosaic|sankey|micro-|velocity|kanban-|stages\b|backlog\b|trend\b)/)

    const queueCss = readFileSync(new URL('./PRWorkQueue.css', import.meta.url), 'utf8')
    expect(queueCss).not.toMatch(/#[0-9a-fA-F]{3,8}\b/)
    expect(queueCss).not.toContain('backdrop-filter')
    expect(queueCss).not.toContain('transition: all')
    expect(queueCss).not.toContain('color-mix(in srgb')
    expect(queueCss).not.toMatch(/\.ant-btn[^}]*!important/)
    expect(queueCss).toContain('[data-workspace-theme="realDark"]')
    expect(queueCss).toContain(':focus-visible')
    expect(queueCss).toContain('@media (forced-colors: active)')
  })

  it('renders single-viewport table shell, grouped reason pills with conflict, toolbar controls, timestamps, and pagination', () => {
    const { html, calledParams } = renderWorkBoard()

    expect(calledParams[0]).toEqual({
      sort_by: 'updated_desc',
      page: 1,
      page_size: 20,
    })

    expect(html).toContain('pr-work-board-card')
    expect(html).toContain('pr-work-command-bar')
    expect(html).toContain('pr-work-filter-strip')
    expect(html).toContain('pr-work-filter-group')
    expect(html).toContain('全部非草稿')
    expect(html).toContain('待办计数说明')
    expect(html).toContain('合并冲突')
    expect(html).toContain('待确认合入')
    expect(html).toContain('pr-work-pill is-zero')
    expect(html).toContain('搜索 PR 编号 / 标题 / 作者')
    expect(html).toContain('最近活跃')
    expect(html).toContain('全部活跃期')
    expect(html).toContain('排除合并冲突')
    expect(html).toContain('pr-work-table-scroll')
    expect(html).toContain('ant-table-thead')
    expect(html).toContain('#16335')
    expect(html).toContain('demo-author')
    expect(html).toContain('/pr-pipeline/16335')
    expect(html).toContain('pr-work-tag--conflict')
    expect(html).toContain('pr-work-time-primary')
    expect(html).toContain('pr-work-time-secondary')
    expect(html).toContain('更新于 ')
    expect(html).toContain('创建于 ')
    expect(html).toContain('共 1,120 条')
    expect(html).toContain('ant-pagination-options-size-changer')

    // PR #16335 has both reasons:['conflict'] and has_conflict:true -> rendered once,
    // PR #16336 has has_conflict:true without 'conflict' in reasons -> still rendered once.
    const conflictTagMatches = html.match(/pr-work-tag--conflict/g) ?? []
    expect(conflictTagMatches).toHaveLength(2)
  })

  it('parses URL search params into sort_by, search, active_days, exclude_conflicts, reason, and page', () => {
    const { html, calledParams } = renderWorkBoard(
      '/pr-pipeline/kanban?reason=ci_failed&sort=created_asc&days=30&no_conflict=1&q=mrope&page=2',
      { scopeBranches: ['main'] },
    )

    expect(calledParams[0]).toEqual({
      base_branch: ['main'],
      reason: 'ci_failed',
      sort_by: 'created_asc',
      search: 'mrope',
      active_days: 30,
      exclude_conflicts: true,
      page: 2,
      page_size: 20,
    })

    expect(html).toContain('清空筛选')
    expect(html).toContain('value="mrope"')
    expect(html).toContain('滞留最久')
    expect(html).toContain('近 30 天活跃')
    expect(html).toContain('pr-work-conflict-toggle is-checked')
    expect(html).toMatch(/pr-work-pill is-active[^>]*aria-pressed="true"[^>]*>.*CI 失败/)
  })

  it('sanitizes invalid URL params cleanly back to defaults', () => {
    const { calledParams } = renderWorkBoard(
      '/pr-pipeline/kanban?reason=unknown&sort=invalid&days=999&no_conflict=0&page=-5',
    )

    expect(calledParams[0]).toEqual({
      sort_by: 'updated_desc',
      page: 1,
      page_size: 20,
    })
  })

  it('adapts search placeholder and external GitHub links in community read-only mode', () => {
    const { html } = renderWorkBoard('/pr-pipeline/kanban', {
      permissions: ['community.pr.read'],
    })

    expect(html).toContain('placeholder="搜索 PR 编号 / 标题"')
    expect(html).not.toContain('搜索 PR 编号 / 标题 / 作者')
    expect(html).toContain('https://github.com/vllm-project/vllm-ascend/pull/16335')
    expect(html).not.toContain('href="/pr-pipeline/16335"')
  })

  it('renders error alert inside work-board shell when work-queue query fails', () => {
    const client = new QueryClient()
    client.setQueryData(['current-user'], { is_active: true, permissions: ['pr.read'] })
    vi.spyOn(prHooks, 'usePRWorkQueue').mockReturnValue({
      data: undefined,
      isLoading: false,
      isFetching: false,
      isPlaceholderData: false,
    } as ReturnType<typeof prHooks.usePRWorkQueue>)
    try {
      const html = renderToStaticMarkup(
        <QueryClientProvider client={client}>
          <MemoryRouter initialEntries={['/pr-pipeline/kanban']}>
            <WorkBoard
              scope={{ all_time: true }}
              branches={['main']}
              onBranchesChange={() => {}}
            />
          </MemoryRouter>
        </QueryClientProvider>,
      )
      expect(html).toContain('pr-work-board-card')
      expect(html).toContain('当前待办读取失败，请刷新重试')
    } finally {
      client.clear()
    }
  })
})

describe('PR 交付概览（DeliveryOverview）', () => {
  it('defaults to sort_by updated_desc, shows conflict reason bar and updated/created timestamps', () => {
    const client = new QueryClient()
    client.setQueryData(['current-user'], { is_active: true, permissions: ['pr.read'] })
    client.setQueryDefaults(['pr-pipeline-work-queue'], { initialData: baseQueue })
    client.setQueryDefaults(['pr-pipeline-activity'], { initialData: { created: 42, merged: 28, closed: 5 } })
    const spy = vi.spyOn(prHooks, 'usePRWorkQueue')

    try {
      const html = renderToStaticMarkup(
        <QueryClientProvider client={client}>
          <MemoryRouter initialEntries={['/pr-pipeline']}>
            <DeliveryOverview
              scope={{ all_time: true, base_branch: ['main'] }}
              onDrillDown={() => {}}
            />
          </MemoryRouter>
        </QueryClientProvider>,
      )

      expect(spy).toHaveBeenCalledWith({
        base_branch: ['main'],
        sort_by: 'updated_desc',
        page: 1,
        page_size: 4,
      })
      expect(html).toContain('当前待办')
      expect(html).toContain('待办原因')
      expect(html).toContain('合并冲突')
      expect(html).toContain('/pr-pipeline/kanban?reason=conflict')
      expect(html).toContain('更新于 ')
      expect(html).toContain('创建于 2026-08-20')
      expect(html).toContain('更新于 2026-08-30')
    } finally {
      client.clear()
    }
  })

  it('handles payloads missing optional conflict count and updated_at cleanly in community mode', () => {
    const partialQueue = {
      open_count: 2,
      draft_count: 0,
      total: 2,
      matched: 2,
      counts: {
        first_review: 1,
        reviewing: 1,
        changes: 0,
        ci_failed: 0,
        ci_running: 0,
        ci_unknown: 0,
        verify: 0,
      },
      items: [
        {
          pr_number: 99,
          title: 'PR row without updated_at',
          author: 'demo',
          base_branch: 'main',
          created_at: '2026-08-01T00:00:00Z',
          reasons: ['first_review'],
        },
      ],
    } as unknown as PRWorkQueue

    const client = new QueryClient()
    client.setQueryData(['current-user'], { is_active: true, permissions: ['community.pr.read'] })
    client.setQueryDefaults(['pr-pipeline-work-queue'], { initialData: partialQueue })
    client.setQueryDefaults(['pr-pipeline-activity'], { initialData: { created: 2, merged: 1, closed: 0 } })

    try {
      const html = renderToStaticMarkup(
        <QueryClientProvider client={client}>
          <MemoryRouter initialEntries={['/pr-pipeline']}>
            <DeliveryOverview
              scope={{ all_time: true }}
              onDrillDown={() => {}}
            />
          </MemoryRouter>
        </QueryClientProvider>,
      )

      expect(html).toContain('https://github.com/vllm-project/vllm-ascend/pull/99')
      expect(html).toContain('创建于 ')
      expect(html).toContain('合并冲突')
      expect(html).not.toContain('/pr-pipeline/kanban?reason=conflict')
    } finally {
      client.clear()
    }
  })

  it('renders error alert when work-queue query fails', () => {
    const client = new QueryClient()
    client.setQueryData(['current-user'], { is_active: true, permissions: ['pr.read'] })
    vi.spyOn(prHooks, 'usePRWorkQueue').mockReturnValue({
      data: undefined,
      isLoading: false,
      isPlaceholderData: false,
    } as ReturnType<typeof prHooks.usePRWorkQueue>)

    try {
      const html = renderToStaticMarkup(
        <QueryClientProvider client={client}>
          <MemoryRouter initialEntries={['/pr-pipeline']}>
            <DeliveryOverview
              scope={{ all_time: true }}
              onDrillDown={() => {}}
            />
          </MemoryRouter>
        </QueryClientProvider>,
      )

      expect(html).toContain('当前待办读取失败，请刷新重试')
    } finally {
      client.clear()
    }
  })
})
