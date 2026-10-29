export type NightlyWorkflow = {
  id: number;
  run_id: number;
  run_number?: number;
  workflow_name: string;
  branch?: string | null;
};
