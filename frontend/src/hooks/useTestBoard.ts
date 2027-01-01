import { keepPreviousData, useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import * as testBoardApi from '../services/testBoard'

export const useTestOverview = (days: number = 7, enabled = true, limited = false) => {
  return useQuery({
    queryKey: [limited ? 'public-test-overview' : 'test-board-overview', days],
    queryFn: () => testBoardApi.getOverview(days, limited),
    enabled,
    placeholderData: keepPreviousData,
  })
}

export const useTestSuites = (enabled = true, limited = false) => {
  return useQuery({
    queryKey: [limited ? 'public-test-suites' : 'test-board-suites'],
    queryFn: () => testBoardApi.getSuites(limited),
    enabled,
  })
}

export const useTestCases = (params?: {
  test_type?: string
  suite_name?: string
  module_name?: string
  hardware?: string
  result?: string
  health_level?: string
  is_flaky?: boolean
  owner?: string
  sort?: string
  order?: string
  include_stale?: boolean
  page?: number
  per_page?: number
}, enabled = true) => {
  return useQuery({
    queryKey: ['test-board-cases', params],
    queryFn: () => testBoardApi.getCases(params),
    enabled,
    placeholderData: keepPreviousData,
  })
}

export const useFilterOptions = (enabled = true) => {
  return useQuery({
    queryKey: ['test-board-filter-options'],
    queryFn: () => testBoardApi.getFilterOptions(),
    enabled,
  })
}

export const useFlakyCases = (params?: {
  min_flip_rate?: number
  days?: number
  suite_name?: string
  module_name?: string
  sort?: string
  order?: string
  page?: number
  per_page?: number
}, enabled = true) => {
  return useQuery({
    queryKey: ['test-board-flaky', params],
    queryFn: () => testBoardApi.getFlakyCases(params),
    enabled,
    placeholderData: keepPreviousData,
  })
}

export const useFailureBreakdown = (params?: {
  days?: number
  category?: string
  suite_name?: string
}, enabled = true) => {
  return useQuery({
    queryKey: ['test-board-failures', params],
    queryFn: () => testBoardApi.getFailureBreakdown(params),
    enabled,
    placeholderData: keepPreviousData,
  })
}

export const useOwnerMatrix = (enabled = true) => {
  return useQuery({
    queryKey: ['test-board-owners'],
    queryFn: testBoardApi.getOwnerMatrix,
    enabled,
  })
}

export const useModuleHealth = (enabled = true) => {
  return useQuery({
    queryKey: ['test-board-modules'],
    queryFn: testBoardApi.getModuleHealth,
    enabled,
  })
}

export const useTestCaseFeatureMatrix = () => {
  return useQuery({
    queryKey: ['test-board-case-matrix'],
    queryFn: testBoardApi.getCaseFeatureMatrix,
  })
}

export const useCoverageBreadth = (params?: {
  page?: number
  per_page?: number
  module?: string
  sort?: string
  order?: string
}, active = true) => {
  return useQuery({
    queryKey: ['test-board-coverage-breadth', params],
    queryFn: () => testBoardApi.getCoverageBreadth(params),
    enabled: active,
    placeholderData: keepPreviousData,
    refetchInterval: active ? 600000 : false,
  })
}

export const useCoverageLines = (params?: {
  page?: number
  per_page?: number
  sort?: string
  order?: string
}, active = true) => {
  return useQuery({
    queryKey: ['test-board-coverage-lines', params],
    queryFn: () => testBoardApi.getCoverageLines(params),
    enabled: active,
    placeholderData: keepPreviousData,
    refetchInterval: active ? 600000 : false,
  })
}

export const useE2ECoverage = (active = true) => {
  return useQuery({
    queryKey: ['test-board-coverage-e2e'],
    queryFn: testBoardApi.getE2ECoverage,
    enabled: active,
    refetchInterval: active ? 600000 : false,
  })
}

export const useCoverageSyncStatus = (active = true) => {
  return useQuery({
    queryKey: ['test-board-coverage-status'],
    queryFn: testBoardApi.getCoverageSyncStatus,
    enabled: active,
    refetchInterval: active ? 600000 : false,
  })
}

export const useTriggerCoverageSync = () => {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (source: string) => testBoardApi.triggerCoverageSync(source),
    onSuccess: () => {
      queryClient.invalidateQueries({
        predicate: (query) =>
          typeof query.queryKey[0] === 'string' && query.queryKey[0].startsWith('test-board-coverage'),
      })
    },
  })
}

export const useTriggerSync = () => {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: testBoardApi.triggerSync,
    onSuccess: (data) => {
      if (data?.error) return
      queryClient.invalidateQueries({
        predicate: (query) =>
          typeof query.queryKey[0] === 'string' && query.queryKey[0].startsWith('test-board'),
      })
    },
  })
}

export const useUpdateCase = () => {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ caseId, payload }: { caseId: number; payload: testBoardApi.TestCaseUpdatePayload }) =>
      testBoardApi.updateCase(caseId, payload),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['test-board-cases'] })
      queryClient.invalidateQueries({ queryKey: ['test-board-overview'] })
      queryClient.invalidateQueries({ queryKey: ['test-board-flaky'] })
    },
  })
}

// ---------------------------------------------------------------------------
