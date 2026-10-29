import { ProTable, type ProColumns } from '@ant-design/pro-components';
import type { NightlyCase } from './data';

export default function NightlyCases() {
  const columns: ProColumns<NightlyCase>[] = [
    { title: '日期', dataIndex: 'date', search: true },
    { title: '用例名', dataIndex: 'case_name', search: true },
    { title: '模型名', dataIndex: 'model_name' },
    { title: '负责人', dataIndex: 'owner', search: true },
    { title: '分支', dataIndex: 'source_branch', search: true },
  ];
  return <>
    <ProTable<NightlyCase> rowKey="id" headerTitle="Nightly 用例配置快照" columns={columns}
      search={false} options={{ density: true, setting: true }} pagination={{ pageSize: 20 }} dataSource={[]} />
  </>;
}
