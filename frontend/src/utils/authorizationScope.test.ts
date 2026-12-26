import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { QueryClient } from '@tanstack/react-query'
import axios, { AxiosError, type AxiosAdapter } from 'axios'
import api, { clearSession, longTimeoutApiClient } from '../services/api'
import { authorizationScope, enterAuthorizationScope } from './authorizationScope'

function storage() {
  const data = new Map<string, string>()
  return {
    getItem: (key: string) => data.get(key) ?? null,
    setItem: (key: string, value: string) => data.set(key, value),
    removeItem: (key: string) => data.delete(key),
  }
}

beforeEach(() => {
  vi.stubGlobal('sessionStorage', storage())
  vi.stubGlobal('localStorage', storage())
  vi.stubGlobal('window', new EventTarget())
  localStorage.setItem('access_token', 'test')
  localStorage.setItem('refresh_token', 'refresh')
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

const user = { id: 12, is_active: true, authorization_version: '1', permissions: ['project.read'] }
const diagnosis = 'issue_diagnosis_session_v1'

describe('authorization scope', () => {
  it.each([{ id: 8 }, { authorization_version: '2' }, { is_active: false }, { permissions: [] }])(
    'discards business data when identity or permissions change (%j)', change => {
      const client = new QueryClient()
      enterAuthorizationScope(client, authorizationScope(user))
      sessionStorage.setItem(diagnosis, 'private')
      client.setQueryData(['current-user'], { ...user, ...change })
      client.setQueryData(['private-report', 24], 'private')
      enterAuthorizationScope(client, authorizationScope({ ...user, ...change }))
      expect(client.getQueryData(['current-user'])).toEqual({ ...user, ...change })
      expect(client.getQueryData(['private-report', 24])).toBeUndefined()
      expect(sessionStorage.getItem(diagnosis)).toBeNull()
      client.clear()
    },
  )

  it('preserves diagnosis for the same authorization, and clears it but not preferences on logout', () => {
    const client = new QueryClient()
    enterAuthorizationScope(client, authorizationScope(user))
    sessionStorage.setItem(diagnosis, 'private')
    localStorage.setItem('theme', 'light')
    enterAuthorizationScope(client, authorizationScope(user))
    expect(sessionStorage.getItem(diagnosis)).toBe('private')
    clearSession()
    expect(sessionStorage.getItem(diagnosis)).toBeNull()
    expect(localStorage.getItem('access_token')).toBeNull()
    expect(localStorage.getItem('refresh_token')).toBeNull()
    expect(localStorage.getItem('theme')).toBe('light')
  })

  it('requests permission refresh after a business 403 and never retries or logs out', async () => {
    const listener = vi.fn()
    window.addEventListener('dashboard:permission-denied', listener)
    const adapter: AxiosAdapter = vi.fn(async config => {
      throw new AxiosError('denied', 'ERR_BAD_REQUEST', config, undefined, {
        config, headers: {}, data: {}, status: 403, statusText: 'Forbidden',
      })
    })
    for (const client of [api, longTimeoutApiClient]) {
      await expect(client.post('/business', {}, { adapter })).rejects.toThrow('denied')
    }
    await expect(api.get('/auth/me', { adapter })).rejects.toThrow('denied')
    expect(listener).toHaveBeenCalledTimes(2)
    expect(adapter).toHaveBeenCalledTimes(3)
    expect(localStorage.getItem('access_token')).toBe('test')
  })

  it('rejects a late 401 refresh response after logout', async () => {
    const refresh = vi.spyOn(axios, 'post').mockImplementationOnce(async () => {
      clearSession()
      return { data: { access_token: 'late', refresh_token: 'late' } }
    })
    await expect(api.get('/business', { adapter: async config => {
      throw new AxiosError('expired', 'ERR_BAD_REQUEST', config, undefined, {
        config, headers: {}, data: {}, status: 401, statusText: 'Unauthorized',
      })
    } })).rejects.toThrow('expired')
    expect(refresh).toHaveBeenCalledOnce()
    expect(localStorage.getItem('access_token')).toBeNull()
  })
})
