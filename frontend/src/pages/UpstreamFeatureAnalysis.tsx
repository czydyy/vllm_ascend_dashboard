import { useEffect, useRef, useState } from 'react'
import {
  ExportOutlined,
  FullscreenExitOutlined,
  FullscreenOutlined,
  GithubOutlined,
  InfoCircleOutlined,
  RadarChartOutlined,
  ReloadOutlined,
} from '@ant-design/icons'
import { LoadingRing } from '../components/LoadingFeedback'
import './UpstreamFeatureAnalysis.css'

export const UPSTREAM_FEATURE_RADAR_URL = 'https://yinxiaoyun-tech.github.io/get-feature2/analysis-dashboard/'
export const ADAPTATION_TRACKING_URL = 'https://github.com/orgs/ascend-feature-tracking/projects/1/views/1'

const FRAME_TITLE = '上游特性雷达 · 分析看板'
// Allow the source's dialogs, file pickers and links without top navigation or downloads.
const FRAME_SANDBOX = 'allow-scripts allow-same-origin allow-forms allow-modals allow-popups allow-popups-to-escape-sandbox'
const LOAD_TIMEOUT_MS = 20_000

type LoadStatus = 'loading' | 'ready' | 'failed'

export default function UpstreamFeatureAnalysis() {
  const panelRef = useRef<HTMLDivElement>(null)
  const [frameKey, setFrameKey] = useState(0)
  const [status, setStatus] = useState<LoadStatus>('loading')
  const [fullscreen, setFullscreen] = useState(false)

  useEffect(() => {
    if (status !== 'loading') return
    const timer = window.setTimeout(() => {
      setStatus(current => current === 'loading' ? 'failed' : current)
    }, LOAD_TIMEOUT_MS)
    return () => window.clearTimeout(timer)
  }, [frameKey, status])

  useEffect(() => {
    const syncFullscreen = () => setFullscreen(document.fullscreenElement === panelRef.current)
    document.addEventListener('fullscreenchange', syncFullscreen)
    return () => document.removeEventListener('fullscreenchange', syncFullscreen)
  }, [])

  function reload() {
    setStatus('loading')
    setFrameKey(key => key + 1)
  }

  function toggleFullscreen() {
    if (document.fullscreenElement) {
      void document.exitFullscreen().catch(() => {})
      return
    }
    void panelRef.current?.requestFullscreen().catch(() => {})
  }

  const loading = status === 'loading'
  const failed = status === 'failed'

  return (
    <div className="ufa-page" ref={panelRef}>
      <div className="ufa-toolbar">
        <div className="ufa-toolbar-inner">
          <div className="ufa-heading">
            <span className="ufa-icon" aria-hidden="true"><RadarChartOutlined /></span>
            <span className="ufa-title">上游特性分析</span>
            <span className="ufa-badge">外部站点</span>
          </div>
          <div className="ufa-actions">
            <span className="ufa-entry-wrap">
              <a
                className="ufa-entry"
                href={ADAPTATION_TRACKING_URL}
                target="_blank"
                rel="noopener noreferrer"
                aria-label="查看正在适配的特性（在新窗口打开 GitHub Projects：vLLM-Ascend 适配追踪）"
                aria-describedby="ufa-adaptation-tip"
              >
                <GithubOutlined aria-hidden="true" />
                <span className="ufa-entry-label">查看正在适配的特性</span>
                <ExportOutlined className="ufa-entry-arrow" aria-hidden="true" />
              </a>
              <span className="ufa-tip" id="ufa-adaptation-tip" role="tooltip">
                <span className="ufa-tip-arrow" aria-hidden="true" />
                <strong className="ufa-tip-title">GitHub Projects · vLLM-Ascend 适配追踪</strong>
                <span className="ufa-tip-body">在新窗口查看正在适配的各项特性的进展。需要登录有权限的 GitHub 账号。</span>
              </span>
            </span>
            <span className="ufa-divider" aria-hidden="true" />
            <span className="ufa-source">
              <InfoCircleOutlined aria-hidden="true" />
              由上游特性雷达提供
            </span>
            <span className="ufa-divider" aria-hidden="true" />
            <button
              type="button"
              className="ufa-tool"
              onClick={reload}
              disabled={loading}
              title="重新加载分析看板"
              aria-label="重新加载分析看板"
            >
              <ReloadOutlined spin={loading} aria-hidden="true" />
              <span className="ufa-tool-label">刷新</span>
            </button>
            <a
              className="ufa-tool"
              href={UPSTREAM_FEATURE_RADAR_URL}
              target="_blank"
              rel="noopener noreferrer"
              title="在新窗口打开源站"
              aria-label="在新窗口打开源站"
            >
              <ExportOutlined aria-hidden="true" />
              <span className="ufa-tool-label">新窗口打开</span>
            </a>
            <button
              type="button"
              className="ufa-tool ufa-tool-icon"
              onClick={toggleFullscreen}
              title={fullscreen ? '退出全屏' : '全屏查看'}
              aria-label={fullscreen ? '退出全屏' : '全屏查看'}
              aria-pressed={fullscreen}
            >
              {fullscreen ? <FullscreenExitOutlined aria-hidden="true" /> : <FullscreenOutlined aria-hidden="true" />}
            </button>
          </div>
        </div>
      </div>

      <div className="ufa-stage" aria-busy={loading}>
        <div className="ufa-loading" role="status" hidden={!loading}>
          <LoadingRing />
          <span>正在加载分析看板…</span>
          <span className="ufa-loading-note">首次加载需下载约 13 MB 归档数据</span>
        </div>
        <div className="ufa-error" role="alert" hidden={!failed}>
          <span className="ufa-error-icon" aria-hidden="true"><InfoCircleOutlined /></span>
          <h2>分析看板暂时无法加载</h2>
          <p>可能是网络受限或源站暂时不可用。你可以重新加载，或在新窗口直接打开源站。</p>
          <div className="ufa-error-actions">
            <button type="button" className="ufa-primary-button" onClick={reload}>重新加载</button>
            <a
              className="ufa-secondary-button"
              href={UPSTREAM_FEATURE_RADAR_URL}
              target="_blank"
              rel="noopener noreferrer"
            >
              在新窗口打开
            </a>
          </div>
        </div>
        <iframe
          key={frameKey}
          className="ufa-frame"
          src={UPSTREAM_FEATURE_RADAR_URL}
          title={FRAME_TITLE}
          referrerPolicy="strict-origin-when-cross-origin"
          sandbox={FRAME_SANDBOX}
          onLoad={() => setStatus('ready')}
        />
      </div>
    </div>
  )
}
