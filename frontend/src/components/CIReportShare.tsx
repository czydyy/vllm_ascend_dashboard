import { useState } from 'react'
import { Button, Dropdown, Input, Modal, Space, message } from 'antd'
import { ShareAltOutlined } from '@ant-design/icons'
import api from '../services/api'
import { responseErrorText } from '../utils/requestError'

export function CIReportShare({ id }: { id: number }) {
  const [pending, setPending] = useState(false)
  const [link, setLink] = useState('')
  const path = `/ci/failure-analysis/${id}/share`
  const create = async (allowDownload: boolean) => {
    setPending(true)
    try {
      const { data } = await api.post<{ share_token: string }>(path, { allow_download: allowDownload })
      setLink(`${window.location.origin}/share/${data.share_token}`)
    } catch (err) {
      message.error(responseErrorText(err) || '创建分享链接失败')
    } finally {
      setPending(false)
    }
  }
  const revoke = () => Modal.confirm({
    title: '撤销该报告所有分享链接？',
    okText: '撤销分享',
    okButtonProps: { danger: true },
    onOk: async () => {
      try {
        await api.delete(path)
        setLink('')
        message.success('分享已撤销')
      } catch (err) {
        message.error(responseErrorText(err) || '撤销分享失败')
        throw err
      }
    },
  })

  return (
    <>
      <Dropdown trigger={['click']} menu={{
        items: [
          { key: 'read', label: '创建只读链接（24 小时）' },
          { key: 'download', label: '创建可下载链接（24 小时）' },
          { key: 'revoke', label: '撤销全部分享', danger: true },
        ],
        onClick: ({ key }) => key === 'revoke' ? revoke() : void create(key === 'download'),
      }}>
        <Button size="small" icon={<ShareAltOutlined />} loading={pending}>分享</Button>
      </Dropdown>
      <Modal open={!!link} title="任何持有链接的人均可访问，24 小时内有效"
        onCancel={() => setLink('')} footer={null} destroyOnHidden>
        <Space.Compact style={{ width: '100%' }}>
          <Input readOnly value={link} onFocus={e => e.target.select()} />
          <Button onClick={async () => {
            try {
              await navigator.clipboard.writeText(link)
              message.success('已复制')
            } catch {
              message.info('请选中链接手动复制')
            }
          }}>复制链接</Button>
        </Space.Compact>
      </Modal>
    </>
  )
}
