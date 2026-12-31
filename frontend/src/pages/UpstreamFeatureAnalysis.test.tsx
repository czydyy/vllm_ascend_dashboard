import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it } from 'vitest'
import UpstreamFeatureAnalysis, {
  ADAPTATION_TRACKING_URL,
  UPSTREAM_FEATURE_RADAR_URL,
} from './UpstreamFeatureAnalysis'

it('embeds the upstream radar dashboard in a restricted cross-origin frame', () => {
  const html = renderToStaticMarkup(<UpstreamFeatureAnalysis />)
  expect(UPSTREAM_FEATURE_RADAR_URL).toBe('https://yinxiaoyun-tech.github.io/get-feature2/analysis-dashboard/')
  expect(html).toContain(`src="${UPSTREAM_FEATURE_RADAR_URL}"`)
  expect(html).toContain('title="上游特性雷达 · 分析看板"')
  expect(html).toContain('sandbox="allow-scripts allow-same-origin allow-forms allow-modals allow-popups allow-popups-to-escape-sandbox"')
  expect(html).toMatch(/referrerpolicy="strict-origin-when-cross-origin"/i)
  expect(html).not.toContain('allow-top-navigation')
  expect(html).not.toContain('allow-downloads')
})

it('renders loading state and recovery actions for an unavailable source', () => {
  const html = renderToStaticMarkup(<UpstreamFeatureAnalysis />)
  expect(html).toContain('aria-busy="true"')
  expect(html).toContain('role="status"')
  expect(html).toContain('正在加载分析看板…')
  expect(html).toContain('首次加载需下载约 13 MB 归档数据')
  expect(html).toContain('role="alert"')
  expect(html).toContain('分析看板暂时无法加载')
  expect(html).toContain('重新加载')
  expect(html).toContain('aria-label="重新加载分析看板"')
  expect(html).toContain('aria-label="在新窗口打开源站"')
  expect(html).toContain('aria-label="全屏查看"')
  expect(html).toContain('target="_blank"')
  expect(html).toContain('rel="noopener noreferrer"')
})

it('renders the adaptation tracking entry with its hover explanation in the top toolbar', () => {
  const html = renderToStaticMarkup(<UpstreamFeatureAnalysis />)
  expect(ADAPTATION_TRACKING_URL).toBe('https://github.com/orgs/ascend-feature-tracking/projects/1/views/1')
  expect(html).toContain(`href="${ADAPTATION_TRACKING_URL}"`)
  expect(html).toContain('aria-label="查看正在适配的特性（在新窗口打开 GitHub Projects：vLLM-Ascend 适配追踪）"')
  expect(html).toContain('aria-describedby="ufa-adaptation-tip"')
  expect(html).toContain('class="ufa-entry-wrap"')
  expect(html).toContain('class="ufa-entry"')
  expect(html).toContain('class="ufa-entry-label">查看正在适配的特性</span>')
  expect(html).toContain('id="ufa-adaptation-tip"')
  expect(html).toContain('role="tooltip"')
  expect(html).toContain('GitHub Projects · vLLM-Ascend 适配追踪')
  expect(html).toContain('在新窗口查看正在适配的各项特性的进展。需要登录有权限的 GitHub 账号。')
  expect(html).toContain('target="_blank"')
  expect(html).toContain('rel="noopener noreferrer"')
  expect(html).not.toContain('title="在新窗口打开 GitHub Projects')
  // The external entry belongs to the toolbar, not to the embedded iframe URL.
  expect(html.indexOf(ADAPTATION_TRACKING_URL)).toBeLessThan(html.indexOf('由上游特性雷达提供'))
  expect(html.match(/<iframe/g)).toHaveLength(1)
  expect(html).not.toContain(`src="${ADAPTATION_TRACKING_URL}"`)
})
