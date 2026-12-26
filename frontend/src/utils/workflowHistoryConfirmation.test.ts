import { beforeEach, describe, expect, it, vi } from 'vitest'
import { CanceledError } from 'axios'
import api from '../services/api'
import { saveHistoryWithConfirmation, type WorkflowStatusWatchConfig } from './workflowStatusConfig'

vi.mock('../services/api', () => ({ default: { put: vi.fn() } }))

const payload: WorkflowStatusWatchConfig = {
  defaultRepository: null, syncIntervalMinutes: 10, syncDaysBack: 30, retentionDays: 14,
  failureTrackingRetentionDays: 14, filterEnabled: true, rules: [],
}
const challenge = {
  isAxiosError: true,
  response: { status: 409, data: { detail: { code: 'confirm_history_analysis', before: 7, after: 30 } } },
}
const put = vi.mocked(api.put)

describe('CI history confirmation', () => {
  beforeEach(() => { put.mockReset() })

  it('retries once with the exact server-confirmed range and payload', async () => {
    put.mockRejectedValueOnce(challenge).mockResolvedValueOnce({ data: payload })
    const confirm = vi.fn().mockResolvedValue(true)
    await expect(saveHistoryWithConfirmation(payload, 7, confirm)).resolves.toEqual(payload)
    expect(confirm).toHaveBeenCalledWith(7, 30)
    expect(put).toHaveBeenCalledTimes(2)
    expect(put).toHaveBeenLastCalledWith('/ci/workflow-watch-config', payload, { params: { confirm_history_from: 7 } })
  })

  it('does not submit again if the user cancels', async () => {
    put.mockRejectedValueOnce(challenge)
    await expect(saveHistoryWithConfirmation(payload, 7, async () => false)).rejects.toBeInstanceOf(CanceledError)
    expect(put).toHaveBeenCalledTimes(1)
  })

  it('refuses stale configuration or unauthorized attempts without confirmation', async () => {
    const confirm = vi.fn()
    put.mockRejectedValueOnce(challenge).mockRejectedValueOnce({ isAxiosError: true, response: { status: 403 } })
    await expect(saveHistoryWithConfirmation(payload, 10, confirm)).rejects.toThrow('历史同步范围已变更')
    await expect(saveHistoryWithConfirmation(payload, 7, confirm)).rejects.toMatchObject({ response: { status: 403 } })
    expect(put).toHaveBeenCalledTimes(2)
    expect(confirm).not.toHaveBeenCalled()
  })
})
