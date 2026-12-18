import { afterEach, describe, expect, it, vi } from 'vitest'
import { api, ApiError } from '@/api/client'
import { session } from '@/auth/session'

afterEach(() => {
  vi.restoreAllMocks()
  Object.assign(session.state, { enabled: false })
})

function reply(body: unknown, status: number): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

describe('API calls when signed in', () => {
  it('carry the bearer token', async () => {
    Object.assign(session.state, { enabled: true })
    vi.spyOn(session, 'token').mockReturnValue('tok')
    const fetch = vi.spyOn(globalThis, 'fetch').mockResolvedValue(reply({ runs: [] }, 200))
    await api.runs()
    const headers = fetch.mock.calls[0][1]?.headers as Record<string, string>
    expect(headers.Authorization).toBe('Bearer tok')
  })

  it('turn a 403 into a message saying the action is not permitted', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(reply({ detail: 'ada holds none of: instructor' }, 403))
    const err = await api.stopRun('r1').catch((e: unknown) => e)
    expect(err).toBeInstanceOf(ApiError)
    expect((err as ApiError).message).toBe('Not permitted: ada holds none of: instructor')
  })

  it('start sign-in again on a 401', async () => {
    Object.assign(session.state, { enabled: true })
    const signIn = vi.spyOn(session, 'signIn').mockResolvedValue()
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(reply({ detail: 'token expired' }, 401))
    await expect(api.runs()).rejects.toBeInstanceOf(ApiError)
    expect(signIn).toHaveBeenCalledOnce()
  })

  it('send no Authorization header with sign-in off', async () => {
    const fetch = vi.spyOn(globalThis, 'fetch').mockResolvedValue(reply({ runs: [] }, 200))
    await api.runs()
    const headers = (fetch.mock.calls[0][1]?.headers ?? {}) as Record<string, string>
    expect(headers.Authorization).toBeUndefined()
  })
})
