import type { User } from 'oidc-client-ts'
import { describe, expect, it, vi } from 'vitest'
import { CALLBACK_PATH, ROLES, Session, type SessionDeps, type SignInClient } from '@/auth/session'

const ISSUER = 'http://localhost:8180/realms/orrery'

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

function user(extra: Partial<User> = {}): User {
  return { access_token: 'tok', expired: false, state: undefined, ...extra } as User
}

function fakeClient(current: User | null) {
  const client: SignInClient = {
    getUser: vi.fn(async () => current),
    signinRedirect: vi.fn(async () => undefined),
    signinRedirectCallback: vi.fn(async () => user({ state: '/runs/abc?x=1' })),
    signoutRedirect: vi.fn(async () => undefined),
    events: { addUserLoaded: vi.fn(), addSilentRenewError: vi.fn() },
  }
  return client
}

function deps(
  routes: Record<string, Response>,
  client: SignInClient,
  pathname = '/runs',
): SessionDeps & { replaced: string[]; settings: unknown[] } {
  const replaced: string[] = []
  const settings: unknown[] = []
  return {
    fetch: vi.fn(async (url: RequestInfo | URL) => routes[String(url)] ?? json({}, 404)) as typeof fetch,
    location: { origin: 'http://localhost:8470', pathname, search: '', hash: '' },
    replaceUrl: (url) => replaced.push(url),
    client: (s) => {
      settings.push(s)
      return client
    },
    replaced,
    settings,
  }
}

const config = (enabled: boolean) =>
  json({ enabled, issuer: enabled ? ISSUER : null, console_client: 'orrery-console' })

describe('Session', () => {
  it('grants every role and sends no token with sign-in off', async () => {
    const client = fakeClient(null)
    const session = new Session(deps({ '/api/auth/config': config(false) }, client))
    expect(await session.start()).toBe(true)
    expect(session.state.enabled).toBe(false)
    expect([...session.state.roles]).toEqual([...ROLES])
    expect(session.token()).toBeNull()
    expect(client.signinRedirect).not.toHaveBeenCalled()
  })

  it('sends a signed-out browser to the issuer with PKCE, returning to the page it was on', async () => {
    const client = fakeClient(null)
    const d = deps({ '/api/auth/config': config(true) }, client, '/runs/xyz')
    const session = new Session(d)
    expect(await session.start()).toBe(false)
    expect(client.signinRedirect).toHaveBeenCalledWith({ state: '/runs/xyz' })
    expect(d.settings[0]).toMatchObject({
      authority: ISSUER,
      client_id: 'orrery-console',
      redirect_uri: 'http://localhost:8470' + CALLBACK_PATH,
      response_type: 'code',
    })
  })

  it('treats an expired stored sign-in as signed out', async () => {
    const client = fakeClient(user({ expired: true }))
    const session = new Session(deps({ '/api/auth/config': config(true) }, client))
    expect(await session.start()).toBe(false)
    expect(client.signinRedirect).toHaveBeenCalledOnce()
  })

  it('finishes the callback, returns to the saved page and reads its roles from the server', async () => {
    const client = fakeClient(null)
    const me = json({ enabled: true, actor: 'ada via orrery-console', roles: ['observer'] })
    const d = deps({ '/api/auth/config': config(true), '/api/auth/me': me }, client, CALLBACK_PATH)
    const session = new Session(d)
    expect(await session.start()).toBe(true)
    expect(d.replaced).toEqual(['/runs/abc?x=1'])
    expect(session.token()).toBe('tok')
    expect(session.state.actor).toBe('ada via orrery-console')
    expect(session.can('observer')).toBe(true)
    expect(session.can('instructor')).toBe(false)
  })

  it('never returns to a page off this origin after the callback', async () => {
    const client = fakeClient(null)
    client.signinRedirectCallback = vi.fn(async () => user({ state: 'https://evil.example/' }))
    const me = json({ enabled: true, actor: 'ada', roles: ['observer'] })
    const d = deps({ '/api/auth/config': config(true), '/api/auth/me': me }, client, CALLBACK_PATH)
    await new Session(d).start()
    expect(d.replaced).toEqual(['/'])
  })

  it('reports a user the server grants no orrery role', async () => {
    const client = fakeClient(user())
    const me = json({ detail: 'bob via orrery-console holds none of: observer' }, 403)
    const session = new Session(deps({ '/api/auth/config': config(true), '/api/auth/me': me }, client))
    expect(await session.start()).toBe(true)
    expect(session.state.refused).toContain('holds none of')
    expect(session.state.roles).toEqual([])
  })

  it('signs out at the issuer', async () => {
    const client = fakeClient(user())
    const me = json({ enabled: true, actor: 'ada', roles: ['admin'] })
    const session = new Session(deps({ '/api/auth/config': config(true), '/api/auth/me': me }, client))
    await session.start()
    await session.signOut()
    expect(client.signoutRedirect).toHaveBeenCalledOnce()
  })
})
