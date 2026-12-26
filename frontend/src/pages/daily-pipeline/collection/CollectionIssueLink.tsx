import { usePermissions } from '../../../hooks/usePermissions'
import { useState } from 'react'
import { Button } from 'antd'
import type { DailyCollectionRun } from '../../../types/dailyPipeline'
import DailyIssueDrawer from '../shared/DailyIssueDrawer'

function CollectionIssueLink({ issue, showState = true }: { issue: DailyCollectionRun['issue']; showState?: boolean }) {
  const [open, setOpen] = useState(false)
  const can = usePermissions()
  if (!issue) return <>—</>
  if (!can('daily.issue.read')) return <>#{issue.number}{showState && `-${issue.state === 'open' ? 'open' : 'close'}`}</>
  return <>
    <Button type="link" className="daily-collection-link" onClick={() => setOpen(true)}>
      #{issue.number}{showState && `-${issue.state === 'open' ? 'open' : 'close'}`}
    </Button>
    <DailyIssueDrawer number={issue.number} open={open} onClose={() => setOpen(false)} />
  </>
}

export default CollectionIssueLink
