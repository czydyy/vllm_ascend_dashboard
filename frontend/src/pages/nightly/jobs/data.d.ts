export type CiJob = {
  job_id: number;
  run_id: number;
  job_name: string;
  status: string;
  hardware: string | null;
  github_job_url?: string | null;
};
