import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import * as systemConfigApi from '../services/systemConfig'
import type {
  AppConfigUpdate,
  GitHubOAuthConfigUpdate,
} from '../types/systemConfig'

/**
 * 获取系统配置
 */
export const useSystemConfig = () => {
  return useQuery({
    queryKey: ['system-config'],
    queryFn: systemConfigApi.getSystemConfig,
  })
}

/**
 * 获取系统状态
 */
export const useSystemStatus = (enabled = true) => {
  return useQuery({
    queryKey: ['system-status'],
    enabled,
    queryFn: systemConfigApi.getSystemStatus,
    // 每 30 秒轮询一次状态
    refetchInterval: 30000,
  })
}

/**
 * 更新应用配置
 */
export const useUpdateAppConfig = () => {
  const queryClient = useQueryClient()
  
  return useMutation({
    mutationFn: (data: AppConfigUpdate) => systemConfigApi.updateAppConfig(data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['system-config'] })
    },
  })
}

export const useAddGitHubToken = () => {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (token: string) => systemConfigApi.addGitHubToken(token),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['system-config'] })
    },
  })
}

export const useDeleteGitHubToken = () => {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (tokenId: string) => systemConfigApi.deleteGitHubToken(tokenId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['system-config'] })
    },
  })
}

/**
 * 更新 GitHub OAuth 登录配置
 */
export const useUpdateGitHubOAuthConfig = () => {
  const queryClient = useQueryClient()

  return useMutation({
    mutationFn: (data: GitHubOAuthConfigUpdate) => systemConfigApi.updateGitHubOAuthConfig(data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['system-config'] })
      queryClient.invalidateQueries({ queryKey: ['github-oauth-status'] })
    },
  })
}
