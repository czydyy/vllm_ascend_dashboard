export type NightlyCase = {
  id: number;
  date: string;
  case_name: string;
  model_name: string;
  source_branch: string | null;
  owner: string | null;
};
