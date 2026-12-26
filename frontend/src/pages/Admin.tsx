import { Navigate, useSearchParams } from 'react-router-dom'
import { usePermissions } from '../hooks/usePermissions'
import { firstAllowedPage } from '../utils/routeAccess'

const ADMIN_TAB_REDIRECTS: Record<string, string> = {
  users: '/admin/users',
  'workflow-actions': '/admin/users/permissions',
  config: '/admin/system',
  'project-board': '/admin/project-board-config',
  'ci-board': '/admin/ci-board-config',
  'model-board': '/admin/model-board-config',
  'resource-board': '/admin/resource-dashboard-config',
  'resource-dashboard': '/admin/resource-dashboard-config',
}

function AdminIndexRedirect() {
  const [searchParams] = useSearchParams()
  const can = usePermissions()

  const tab = searchParams.get('tab')
  const mappedTarget = tab && Object.prototype.hasOwnProperty.call(ADMIN_TAB_REDIRECTS, tab)
    ? ADMIN_TAB_REDIRECTS[tab] : undefined
  const targetPath = mappedTarget ?? firstAllowedPage(can, '/admin') ?? '/'

  const nextParams = new URLSearchParams(searchParams)
  nextParams.delete('tab')
  const remainingQuery = nextParams.toString()
  const destination = remainingQuery ? `${targetPath}?${remainingQuery}` : targetPath

  return <Navigate to={destination} replace />
}

export default AdminIndexRedirect
