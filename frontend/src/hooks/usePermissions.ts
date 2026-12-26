import { useMemo } from 'react'
import { useCurrentUser } from './useCurrentUser'
import { permissionCheck } from '../utils/routeAccess'

export function usePermissions() {
  const { data, isError } = useCurrentUser()
  const codes = !isError && data?.is_active ? data.permissions : undefined
  return useMemo(() => permissionCheck(codes), [codes])
}
