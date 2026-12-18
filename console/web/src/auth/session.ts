import { UserManager, WebStorageStateStore, type User, type UserManagerSettings } from 'oidc-client-ts'
import { reactive, readonly } from 'vue'

/** orrery's roles, as the server names them. */
export const ROLES = ['observer', 'trainee', 'author', 'instructor', 'admin'] as const
export type Role = (typeof ROLES)[number]

/** Where Keycloak sends the browser back with the authorization code. */
export const CALLBACK_PATH = '/auth/callback'

interface AuthConfig {
  enabled: boolean
  issuer: string | null
  console_client: string
}

interface Me {
  enabled: boolean
  actor: string | null
  roles: string[]
}

/** The parts of oidc-client-ts the session uses; tests pass a fake. */
export interface SignInClient {
  getUser(): Promise<User | null>
  signinRedirect(args?: { state?: unknown }): Promise<void>
  signinRedirectCallback(url?: string): Promise<User>
  signoutRedirect(): Promise<void>
  events: {
    addUserLoaded(cb: (user: User) => void): void
    addSilentRenewError(cb: (err: Error) => void): void
  }
}

export interface SessionDeps {
  fetch: typeof fetch
  location: Pick<Location, 'origin' | 'pathname' | 'search' | 'hash'>
  replaceUrl: (url: string) => void
  client: (settings: UserManagerSettings) => SignInClient
}

/**
 * The console's sign-in: authorization code with PKCE against the issuer the server names.
 * With sign-in off, every role is granted and no token is sent, as the APIs allow.
 */
export class Session {
  readonly state = reactive({
    ready: false,
    enabled: false,
    actor: null as string | null,
    roles: [] as string[],
    /** Why the signed-in user cannot use the console, when the server grants no role. */
    refused: null as string | null,
  })
  private client: SignInClient | null = null
  private user: User | null = null
  private redirecting = false

  constructor(private readonly deps: SessionDeps) {}

  /** Finish a sign-in in progress or start one; resolves false while the browser leaves. */
  async start(): Promise<boolean> {
    const config = (await (await this.deps.fetch('/api/auth/config')).json()) as AuthConfig
    if (!config.enabled || !config.issuer) {
      this.state.roles = [...ROLES]
      this.state.ready = true
      return true
    }
    this.state.enabled = true
    const origin = this.deps.location.origin
    this.client = this.deps.client({
      authority: config.issuer,
      client_id: config.console_client,
      redirect_uri: origin + CALLBACK_PATH,
      post_logout_redirect_uri: origin + '/',
      response_type: 'code',
      scope: 'openid profile',
      automaticSilentRenew: true,
      userStore: new WebStorageStateStore({ store: window.sessionStorage }),
    })
    this.client.events.addUserLoaded((user) => (this.user = user))
    this.client.events.addSilentRenewError(() => void this.signIn())
    const { pathname, search, hash } = this.deps.location
    if (pathname === CALLBACK_PATH) {
      this.user = await this.client.signinRedirectCallback()
      const back = typeof this.user.state === 'string' && this.user.state.startsWith('/') ? this.user.state : '/'
      this.deps.replaceUrl(back)
    } else {
      this.user = await this.client.getUser()
      if (!this.user || this.user.expired) {
        await this.signIn(pathname + search + hash)
        return false
      }
    }
    await this.loadRoles()
    this.state.ready = true
    return true
  }

  /** The bearer token for an API call, or null with sign-in off. */
  token(): string | null {
    return this.state.enabled ? (this.user?.access_token ?? null) : null
  }

  /** Whether the signed-in user holds ``role``; the server still decides each call. */
  can(role: Role): boolean {
    return this.state.roles.includes(role)
  }

  /** Send the browser to Keycloak, returning to ``back`` afterwards. */
  async signIn(back?: string): Promise<void> {
    if (!this.client || this.redirecting) return
    this.redirecting = true
    const { pathname, search, hash } = this.deps.location
    await this.client.signinRedirect({ state: back ?? pathname + search + hash })
  }

  /** End the session at Keycloak and return to the console's front page. */
  async signOut(): Promise<void> {
    if (!this.client) return
    this.redirecting = true
    await this.client.signoutRedirect()
  }

  private async loadRoles(): Promise<void> {
    const answer = await this.deps.fetch('/api/auth/me', {
      headers: { Authorization: `Bearer ${this.token()}` },
    })
    if (answer.status === 401) {
      await this.signIn()
      return
    }
    if (!answer.ok) {
      const body = (await answer.json().catch(() => ({}))) as { detail?: string }
      this.state.refused = body.detail ?? `${answer.status} ${answer.statusText}`
      return
    }
    const me = (await answer.json()) as Me
    this.state.actor = me.actor
    this.state.roles = me.roles
  }
}

export const session = new Session({
  fetch: (...args) => window.fetch(...args),
  location: window.location,
  replaceUrl: (url) => window.history.replaceState(null, '', url),
  client: (settings) => new UserManager(settings),
})

/** The session's state, read-only, for templates. */
export const sessionState = readonly(session.state)
