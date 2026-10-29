import { ProTable, type ProColumns } from '@ant-design/pro-components';
import { Button } from 'antd';
import { ExportOutlined } from '@ant-design/icons';
import type { CiJob } from './data';

export default function NightlyJobs() {
  const columns: ProColumns<CiJob>[] = [
    { title: '名称', dataIndex: 'job_name', ellipsis: true },
    { title: 'Run ID', dataIndex: 'run_id', search: false },
    { title: '机型', dataIndex: 'hardware', search: false },
    { title: '状态', dataIndex: 'status', search: false, valueEnum: { completed: { text: '已完成', status: 'Success' }, in_progress: { text: '运行中', status: 'Processing' }, queued: { text: '排队中', status: 'Warning' } } },
    { title: '操作', valueType: 'option', render: (_, row) => row.github_job_url ? <Button type="link" icon={<ExportOutlined />} href={row.github_job_url} target="_blank" rel="noopener noreferrer">GitHub</Button> : '-' },
  ];
  return <>
    <ProTable<CiJob> rowKey="job_id" headerTitle="Nightly Jobs" columns={columns}
      search={false} options={{ density: true, setting: true }} pagination={{ pageSize: 20 }} dataSource={[]} />
  </>;
}
