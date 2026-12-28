import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('@/api/stream', () => ({ openStream: () => ({ close: () => undefined }) }))
vi.mock('@/api/client', async (actual) => {
  const real = (await actual()) as typeof import('@/api/client')
  return { ...real, api: { ...real.api, runs: async () => ({ runs: [] }), version: async () => ({ version: '1.2.3+fork' }) } }
})

import App from '@/App.vue'
import { session } from '@/auth/session'
import { router } from '@/router'

function signedInAs(roles: string[], actor = 'ada via orrery-console'): void {
  Object.assign(session.state, { ready: true, enabled: true, actor, roles, refused: null })
}

async function mountApp() {
  const wrapper = mount(App, { global: { plugins: [router] } })
  await router.isReady()
  await flushPromises()
  return wrapper
}

describe('role-based console', () => {
  beforeEach(async () => {
    setActivePinia(createPinia())
    await router.replace('/runs')
  })

  it('shows an observer no scenario library and sends them from it to the runs list', async () => {
    signedInAs(['observer'])
    const wrapper = await mountApp()
    const labels = wrapper.findAll('nav a.rail-link').map((a) => a.text())
    expect(labels).toEqual(['Runs', 'Ports', 'System'])
    await router.push('/scenarios')
    expect(router.currentRoute.value.path).toBe('/runs')
  })

  it('shows an author the scenario library', async () => {
    signedInAs(['observer', 'author'])
    const wrapper = await mountApp()
    expect(wrapper.findAll('nav a.rail-link').map((a) => a.text())).toContain('Scenarios')
    await router.push('/scenarios')
    expect(router.currentRoute.value.path).toBe('/scenarios')
  })

  it('names the signed-in user and offers sign-out', async () => {
    signedInAs(['observer', 'instructor'])
    const signOut = vi.spyOn(session, 'signOut').mockResolvedValue()
    const wrapper = await mountApp()
    const user = wrapper.find('.rail-user')
    expect(user.text()).toBe('ada')
    expect(user.attributes('title')).toBe('ada via orrery-console: observer, instructor')
    await wrapper.find('button[aria-label="Sign out"]').trigger('click')
    expect(signOut).toHaveBeenCalledOnce()
  })

  it('shows the version to every role', async () => {
    signedInAs(['trainee'])
    const wrapper = await mountApp()
    expect(wrapper.find('.rail-version').text()).toBe('1.2.3+fork')
    expect(wrapper.find('.rail-version').attributes('title')).toBe('orrery 1.2.3+fork')
  })

  it('explains a refusal instead of showing the console', async () => {
    signedInAs([])
    session.state.refused = 'bob via orrery-console holds none of: observer'
    const wrapper = await mountApp()
    expect(wrapper.find('[role="alert"]').text()).toContain('holds none of: observer')
  })
})
