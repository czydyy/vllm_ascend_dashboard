import { keepPreviousData, useQuery, type QueryClient } from '@tanstack/react-query'
import * as api from '../services/prPipeline'
import { usePermissions } from './usePermissions'
import type { PRPipelineView } from '../utils/prPipelineViews'

// Refresh only the visible view, with its existing filters, period and pagination.
export function refreshPRView(client: QueryClient, view: PRPipelineView['id'] | 'contributors') {
  return client.refetchQueries({
    type: 'active',
    predicate: ({ queryKey: [key] }) =>
      key === 'pr-pipeline-branches' ||
      (view === 'overview' && (key === 'pr-pipeline-activity' || key === 'pr-pipeline-work-queue')) ||
      (view === 'kanban' && key === 'pr-pipeline-work-queue') ||
      ((view === 'list' || view === 'metrics' || view === 'contributors') && key === `pr-pipeline-${view}`),
  }, { throwOnError: true })
}

const viewQuery = { staleTime: 0, retry: false } as const

export const usePRPipelineBranches = (enabled: boolean) => {
  const limited = !usePermissions()('pr.read')
  return useQuery({
    queryKey: limited ? ['pr-pipeline-branches', 'summary'] : ['pr-pipeline-branches'],
    enabled,
    queryFn: ({ signal }) => api.getBranches(signal, limited),
    staleTime: 5 * 60 * 1000,
    retry: false,
  })
}

export const usePRActivity = (scope: api.PRScope) => {
  const limited = !usePermissions()('pr.read')
  return useQuery({
    ...viewQuery,
    queryKey: ['pr-pipeline-activity', scope, ...(limited ? ['summary'] : [])],
    queryFn: ({ signal }) => api.getActivity(scope, signal, limited),
  })
}

export const usePRWorkQueue = (params: api.PRWorkQueueParams) => {
  const limited = !usePermissions()('pr.read')
  return useQuery({
    ...viewQuery,
    queryKey: ['pr-pipeline-work-queue', params, ...(limited ? ['summary'] : [])],
    queryFn: ({ signal }) => api.getWorkQueue(params, signal, limited),
    placeholderData: keepPreviousData,
  })
}

export const usePRPipelineList = (params: api.PRListParams) => useQuery({
  ...viewQuery,
  queryKey: ['pr-pipeline-list', params],
  queryFn: ({ signal }) => api.getList(params, signal),
  placeholderData: keepPreviousData,
})

export const usePRPipelineMetrics = (scope: api.PRScope) => useQuery({
  ...viewQuery,
  queryKey: ['pr-pipeline-metrics', scope],
  queryFn: ({ signal }) => api.getMetrics(scope, signal),
})

export const usePRPipelineContributors = (
  scope: api.PRScope, type: string, skip: number, limit: number, company?: string, sortBy?: string,
) => useQuery({
  ...viewQuery,
  queryKey: ['pr-pipeline-contributors', scope, type, skip, limit, company, sortBy],
  queryFn: ({ signal }) => api.getContributors(scope, signal, type, skip, limit, company, sortBy),
  placeholderData: keepPreviousData,
})

export const usePRDetail = (prNumber?: number) => {
  return useQuery({
    queryKey: ['pr-pipeline-detail', prNumber],
    queryFn: () => api.getPRDetail(prNumber!),
    enabled: !!prNumber,
  })
}
