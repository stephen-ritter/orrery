import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import { api } from '@/api/client'
import type { PackDetail, PackEntry } from '@/api/types'
import { session } from '@/auth/session'
import PacksView from '@/views/PacksView.vue'

const DEMO: PackEntry = {
  ref: 'demo-sat@1.0.4',
  name: 'demo-sat',
  version: '1.0.4',
  description: 'Stock cFS with a three-wheel rate damper',
  contract: 1,
  cfs: '7.0.1',
  flight_stamp: 'b'.repeat(64),
  wheels: {},
  models: [],
  installed: 0,
  by: 'admin',
  counts: { wheel: 3, thruster: 0, rod: 0 },
  ground: { tlm_port: 2234, cmd_port: 1234, enable_output: { mid: 0x1880, code: 6 } },
}
const DETAIL: PackDetail = { ...DEMO, mapping: 'orrery-link-map 1\ncounts 3 0 0\n', warnings: [] }

async function view(roles: string[]) {
  vi.spyOn(session, 'can').mockImplementation((role) => roles.includes(role))
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/packs', component: PacksView }] })
  await router.push('/packs')
  const wrapper = mount(PacksView, { global: { plugins: [router] } })
  await flushPromises()
  return wrapper
}

describe('PacksView', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.restoreAllMocks()
    vi.spyOn(api, 'packs').mockResolvedValue({ packs: [DEMO] })
    vi.spyOn(api, 'pack').mockResolvedValue(DETAIL)
  })

  it('shows how a scenario flies the pack, its actuators, ground and link map', async () => {
    const wrapper = await view(['author'])
    const text = wrapper.text()
    expect(text).toContain('"demo-sat@1.0.4"')
    expect(text).toContain('3 wheels, 0 thrusters')
    expect(text).toContain('output enable 0x1880 code 6')
    expect(wrapper.find('pre.map').text()).toContain('counts 3 0 0')
  })

  it('shows a pack of modules alone as an add-on, without flight software facts', async () => {
    const modules: PackEntry = {
      ...DEMO,
      ref: 'bsk-modules@0.1.0',
      description: 'A flash lidar',
      contract: null,
      cfs: null,
      flight_stamp: null,
      ground: null,
      wheels: { 'world/bsk_modules.whl': 'a'.repeat(64) },
    }
    vi.spyOn(api, 'packs').mockResolvedValue({ packs: [modules] })
    vi.spyOn(api, 'pack').mockResolvedValue({ ...modules, mapping: null, warnings: [] })
    const wrapper = await view(['author'])
    const text = wrapper.text()
    expect(text).toContain('packs = ["bsk-modules@0.1.0"]')
    expect(text).toContain('modules only')
    expect(text).toContain('world/bsk_modules.whl')
    for (const absent of ['cFS', 'Actuators', 'Flight image', 'Compiled link map']) {
      expect(wrapper.find('section').text()).not.toContain(absent)
    }
  })

  it('offers install and remove to an admin only', async () => {
    const buttons = (w: Awaited<ReturnType<typeof view>>) => w.findAll('button').map((b) => b.text())
    const author = await view(['author'])
    expect(buttons(author)).not.toContain('Install')
    expect(buttons(author)).not.toContain('Remove')
    const admin = await view(['author', 'admin'])
    expect(buttons(admin)).toContain('Install')
    expect(buttons(admin)).toContain('Remove')
  })

  it('installs a chosen zip and selects it', async () => {
    const install = vi.spyOn(api, 'installPack').mockResolvedValue(DEMO)
    const wrapper = await view(['author', 'admin'])
    const input = wrapper.find('input[type="file"]')
    const file = new File([new Uint8Array([0x50, 0x4b])], 'demo-sat.zip', { type: 'application/zip' })
    Object.defineProperty(input.element, 'files', { value: [file] })
    await input.trigger('change')
    await flushPromises()
    expect(install).toHaveBeenCalledWith(file)
  })
})
