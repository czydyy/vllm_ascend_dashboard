/**
 * Project Dashboard API Service
 *
 * 项目看板页面已移除；这里只保留管理后台「项目看板配置」与「系统配置」仍使用的接口。
 */
import api from './api'

export interface ModelSupportEntry {
  [key: string]: string | number | boolean | null | undefined
  model_name: string
  series: string
  support: 'supported' | 'experimental' | 'not_supported' | 'untested'
  note?: string | null
  doc_link?: string | null
  // Feature support flags
  weight_format?: string | null  // e.g., "Bfloat16/W8A8"
  kv_cache_type?: string | null  // e.g., "Bfloat16/Float16"
  supported_hardware?: string | null  // e.g., "A2/A3"
  chunked_prefill?: boolean | null
  automatic_prefix_cache?: boolean | null
  lora?: boolean | null
  speculative_decoding?: boolean | null
  async_scheduling?: boolean | null
  tensor_parallel?: boolean | null
  pipeline_parallel?: boolean | null
  expert_parallel?: boolean | null
  data_parallel?: boolean | null
  prefilled_decode_disaggregation?: boolean | null
  piecewise_aclgraph?: boolean | null
  fullgraph_aclgraph?: boolean | null
  max_model_len?: number | string | null
  mlp_weight_prefetch?: boolean | null
}

export interface FeatureColumn {
  key: string
  title: string
  width: number
  type: 'toggle' | 'multiSelect' | 'input'
  options?: string[]
  placeholder?: string
}

export interface ModelSupportMatrix {
  entries: ModelSupportEntry[]
  featureColumns?: FeatureColumn[]
  source_url: string
  updated_at: string
}

export interface ProjectDashboardConfig {
  id: number
  config_key: string
  config_value: Partial<ModelSupportMatrix> & Record<string, unknown>
  description: string | null
  created_at: string
  updated_at: string
}

/**
 * Update model support matrix (admin only)
 */
export const updateModelSupportMatrix = async (data: { entries: ModelSupportEntry[], featureColumns?: FeatureColumn[] }) => {
  const response = await api.put<{ success: boolean; message: string }>('/project-dashboard/model-support-matrix', data)
  return response.data
}

/**
 * Get all dashboard configs (admin only)
 */
export const getDashboardConfig = async () => {
  const response = await api.get<{ configs: ProjectDashboardConfig[] }>('/project-dashboard/config')
  return response.data
}

/**
 * Rebuild local git cache (admin only) - deletes and reclones repo
 */
export const rebuildLocalCache = async () => {
  const response = await api.post<{ success: boolean; message: string }>('/project-dashboard/cache/rebuild')
  return response.data
}

/**
 * Fix local git cache (admin only) - cleans up locks and resets state without reclone
 */
export const fixLocalCache = async () => {
  const response = await api.post<{ success: boolean; message: string }>('/project-dashboard/github-cache/fix')
  return response.data
}

/**
 * Get force merge PR records
 */
export const getForceMergeRecords = async () => {
  const response = await api.get<{ records: Array<{
    pr_number: number
    pr_title: string
    merged_by_user_id: number
    merged_by_username: string
    merged_at: string
    merge_sha: string
  }> }>('/project-dashboard/force-merge-records')
  return response.data
}
