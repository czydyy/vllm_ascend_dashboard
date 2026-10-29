import { useState } from 'react';
import { Modal } from 'antd';
import { ProTable, type ProColumns } from '@ant-design/pro-components';
import type { NightlyWorkflow } from './data';

export default function NightlySmoke() {
  const [selectedRun, setSelectedRun] = useState<NightlyWorkflow | null>(null);

  const columns: ProColumns<NightlyWorkflow>[] = [
    { title: '运行编号', dataIndex: 'run_number',
      render: (_, row) => row.run_number ?? row.run_id },
    { title: '名称', dataIndex: 'workflow_name' },
    { title: '分支', dataIndex: 'branch' },
    {
      title: '操作',
      valueType: 'option',
      render: (_, row) => (
        <a onClick={() => setSelectedRun(row)}>查看详情</a>
      ),
    },
  ];

  return (
    <>
      <ProTable<NightlyWorkflow>
        rowKey="id"
        headerTitle="Nightly 冒烟运行"
        columns={columns}
        dataSource={[]}
        search={false}
      />

      {/* 这个逻辑需要进行修改，不一定打开modal */}
      <Modal
        title="运行详情"
        open={selectedRun !== null}
        onCancel={() => setSelectedRun(null)}
        footer={null}
      >
        {selectedRun && (
          <>
            <p>运行编号：{selectedRun.run_number ?? selectedRun.run_id}</p>
            <p>名称：{selectedRun.workflow_name}</p>
            <p>分支：{selectedRun.branch ?? '-'}</p>
          </>
        )}
      </Modal>
    </>
  );
}