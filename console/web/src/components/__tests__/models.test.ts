import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '@/api/client'
import type { ModelEntry } from '@/api/types'
import ModelKeyField from '@/components/models/ModelKeyField.vue'

const MINE: ModelEntry = {
  name: 'my_sat',
  library: 'mine',
  writable: true,
  sha256: 'a'.repeat(64),
  summary: { obj: 'sat.obj', files: { 'sat.obj': 120 }, size_m: [2, 1, 1], triangles: 12 },
  warnings: ['sat.obj is 2000 m across; scryer reads metres'],
}
const CHIEF: ModelEntry = { ...MINE, name: 'chief', library: 'examples', writable: false, warnings: [] }
const BSKSAT: ModelEntry = { name: 'bsksat', library: 'builtin', writable: false, sha256: '', summary: {} }

const stubs = { ModelPreview: true, UploadModelDialog: true, RouterLink: { template: '<a><slot /></a>' } }

function field(value: unknown) {
  return mount(ModelKeyField, { props: { value, inputId: 'f-model' }, global: { stubs } })
}

describe('ModelKeyField', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.spyOn(api, 'models').mockResolvedValue({ models: [MINE, CHIEF, BSKSAT] })
  })

  it('offers uploads, examples and scryer keys in their own groups', async () => {
    const wrapper = field('chief')
    await flushPromises()
    const groups = wrapper.findAll('optgroup').map((g) => [g.attributes('label'), g.findAll('option').map((o) => o.text())])
    expect(groups).toEqual([
      ['My models', ['my_sat']],
      ['Examples', ['chief']],
      ['Drawn by scryer', ['bsksat']],
    ])
  })

  it('shows the chosen model with its size and warnings', async () => {
    const wrapper = field('my_sat')
    await flushPromises()
    expect(wrapper.findComponent({ name: 'ModelPreview' }).exists()).toBe(true)
    expect(wrapper.text()).toContain('2.00 × 1.00 × 1.00 m')
    expect(wrapper.text()).toContain('2000 m across')
  })

  it('marks a key the store lacks as a problem rather than a placeholder', async () => {
    const wrapper = field('ghost')
    await flushPromises()
    expect(wrapper.find('select').classes()).toContain('invalid')
    expect(wrapper.text()).toContain('No model named ghost in the model store')
    expect(wrapper.findComponent({ name: 'ModelPreview' }).exists()).toBe(false)
  })

  it('matches a key as scryer does, ignoring case', async () => {
    const wrapper = field('Chief')
    await flushPromises()
    expect(wrapper.text()).not.toContain('No model named')
  })

  it('commits the model picked', async () => {
    const wrapper = field('chief')
    await flushPromises()
    await wrapper.find('select').setValue('my_sat')
    expect(wrapper.emitted('commit')).toEqual([['my_sat']])
  })
})
