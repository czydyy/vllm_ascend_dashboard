import { useState } from 'react'
import { Checkbox, Empty, Flex, Input, Select, Tag, Typography } from 'antd'
import { SearchOutlined } from '@ant-design/icons'
import type { Permission } from '../../services/iam'
import { canDelegate, changeSelection } from './selection'

interface Props {
  catalog: Permission[]
  value?: string[]
  onChange?: (codes: string[]) => void
  sources?: Map<string, string[]>
  id?: string
}

export default function PermissionList({ catalog, value = [], onChange, sources, id }: Props) {
  const [search, setSearch] = useState('')
  const [feature, setFeature] = useState<string>()
  const [onlySelected, setOnlySelected] = useState(false)
  const names = new Map(catalog.map((item) => [item.code, item.name]))
  const selected = new Set(value)
  const available = catalog.filter((item) => onChange ? canDelegate(item) : selected.has(item.code))
  const needle = search.trim().toLowerCase()
  const groups = new Map<string, Permission[]>()
  for (const item of available) {
    if (feature && feature !== item.feature) continue
    if (onlySelected && !selected.has(item.code)) continue
    if (needle && ![item.name, item.code, item.feature].some((text) => text.toLowerCase().includes(needle))) continue
    if (!groups.has(item.feature)) groups.set(item.feature, [])
    groups.get(item.feature)?.push(item)
  }

  return (
    <div className="ws-stack ws-stack--sm">
      <Flex wrap gap={8} align="center">
        <Input
          id={id}
          prefix={<SearchOutlined />}
          placeholder="搜索功能、权限名称或编码"
          aria-label="搜索权限"
          style={{ flex: '1 1 220px' }}
          allowClear
          value={search}
          onChange={(event) => setSearch(event.target.value)}
        />
        <Select
          style={{ flex: '1 1 170px' }}
          allowClear
          showSearch
          aria-label="按功能筛选权限"
          placeholder="全部功能"
          value={feature}
          onChange={setFeature}
          options={Array.from(new Set(available.map((p) => p.feature)), (key) => ({ value: key, label: key }))}
        />
        {onChange && (
          <Checkbox checked={onlySelected} onChange={(event) => setOnlySelected(event.target.checked)}>
            只看已选（{value.length}）
          </Checkbox>
        )}
      </Flex>
      {onChange && (
        <Typography.Text type="secondary">
          只列出可委派项。勾选操作会补选依赖；取消依赖会同步移除相关操作。
        </Typography.Text>
      )}
      <div style={{ maxHeight: onChange ? '36dvh' : '60dvh', overflow: 'auto', overflowWrap: 'anywhere' }}
        tabIndex={0} aria-label="权限清单" role="region">
        {groups.size === 0 && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={available.length ? '没有符合条件的权限' : '暂无业务权限'} />}
        {[...groups].map(([label, entries]) => (
          <section key={label} aria-label={label} style={{ paddingBlock: 8, borderTop: '1px solid var(--border-subtle)' }}>
            <Typography.Text strong>{label}</Typography.Text>
            {entries.map((item) => {
              const source = sources?.get(item.code)
              const content = (
                <Flex vertical gap={2}>
                  <Flex wrap gap={6} align="center">
                    <span>{item.name}</span>
                    {onChange && item.level === 'D' && <Tag color="gold">单独授权</Tag>}
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>{item.code}</Typography.Text>
                  </Flex>
                  <Typography.Text type="secondary" style={{ fontSize: 13 }}>
                    {item.description}
                    {!!item.requires.length && ` · 依赖：${item.requires.map((c) => names.get(c) ?? c).join('、')}`}
                  </Typography.Text>
                  {!!source?.length && <Typography.Text>来源：{source.join('、')}</Typography.Text>}
                </Flex>
              )
              return (
                <div key={item.code} style={{ paddingBlock: 6 }}>
                  {onChange ? (
                    <Checkbox
                      checked={selected.has(item.code)}
                      onChange={(event) => onChange(changeSelection(catalog, value, item.code, event.target.checked))}
                    >
                      {content}
                    </Checkbox>
                  ) : content}
                </div>
              )
            })}
          </section>
        ))}
      </div>
    </div>
  )
}
