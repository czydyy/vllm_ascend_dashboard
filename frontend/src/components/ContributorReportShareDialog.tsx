import { useState } from 'react'
import { Button, Checkbox, Modal, Popconfirm, Space, Typography, message } from 'antd'
import { createContributorReportShare, revokeContributorReportShares, type ContributorReportShare } from '../services/contributorBoard'
import { formatTimezone } from '../utils/timezone'

interface Props {
  reportId: number
  canDownload: boolean
  onClose: () => void
}

export default function ContributorReportShareDialog({ reportId, canDownload, onClose }: Props) {
  const [allowDownload, setAllowDownload] = useState(false)
  const [busy, setBusy] = useState<'create' | 'revoke' | null>(null)
  const [share, setShare] = useState<ContributorReportShare | null>(null)

  async function create() {
    if (busy) return
    setBusy('create')
    try {
      setShare(await createContributorReportShare(reportId, canDownload && allowDownload))
    } catch {
      message.error('创建分享链接失败')
    } finally {
      setBusy(null)
    }
  }

  async function revoke() {
    if (busy) return
    setBusy('revoke')
    try {
      await revokeContributorReportShares(reportId)
      setShare(null)
      setAllowDownload(false)
      message.success('此报告的所有分享链接已撤销')
    } catch {
      message.error('撤销分享链接失败')
    } finally {
      setBusy(null)
    }
  }

  return (
    <Modal open title="分享贡献者报告" onCancel={onClose} closable={!busy} maskClosable={!busy}
      keyboard={!busy} footer={<Space wrap>
        <Popconfirm title="撤销此报告的全部分享链接？" description="所有已发出的链接将立即失效。"
          onConfirm={revoke} disabled={!!busy} okText="撤销" okButtonProps={{ danger: true }}>
          <Button danger loading={busy === 'revoke'} disabled={!!busy}>撤销全部链接</Button>
        </Popconfirm>
        {share
          ? <Button type="primary" onClick={onClose} disabled={!!busy}>完成</Button>
          : <Button type="primary" onClick={create} disabled={!!busy} loading={busy === 'create'}>创建链接</Button>}
      </Space>}>
      {share ? <>
        <Typography.Paragraph>链接有效至 {formatTimezone(share.expires_at)}，{share.allow_download ? '可下载 PDF' : '仅可在线查看'}。</Typography.Paragraph>
        <Typography.Paragraph copyable style={{ overflowWrap: 'anywhere' }}>
          {`${window.location.origin}/share/contributor/${encodeURIComponent(share.share_token)}`}
        </Typography.Paragraph>
      </> : <>
        <Typography.Paragraph>持有链接的人无需登录即可查看此报告。链接 24 小时后失效，请仅发给可信人员。</Typography.Paragraph>
        {canDownload && <Checkbox disabled={!!busy} checked={allowDownload} onChange={e => setAllowDownload(e.target.checked)}>允许下载 PDF</Checkbox>}
      </>}
    </Modal>
  )
}
