import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it } from 'vitest'
import type { RunRecord } from '@/api/types'
import RunChip from '@/components/run/RunChip.vue'

const run = (paused: boolean) =>
  ({
    id: 'r1',
    status: 'flying',
    options: { pace: 5 },
    phases: {},
    clock: { paused, pace: 5, tick: 3, sim_time_s: 3, at: null },
  }) as unknown as RunRecord

describe('RunChip', () => {
  beforeEach(() => setActivePinia(createPinia()))

  it('shows the state and pace without controls for a viewer', () => {
    const w = mount(RunChip, { props: { run: run(false) } })
    expect(w.text()).toContain('Flying')
    expect(w.text()).toContain('5×')
    expect(w.find('button').exists(), 'a button for a viewer').toBe(false)
  })

  it('opens the run controls for an instructor and closes on Escape', async () => {
    const w = mount(RunChip, { props: { run: run(true), canControl: true }, attachTo: document.body })
    expect(w.text()).toContain('Paused')
    expect(w.find('[role=dialog]').exists()).toBe(false)
    await w.find('button.chip').trigger('click')
    expect(w.find('[role=dialog]').text()).toContain('Resume run')
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await w.vm.$nextTick()
    expect(w.find('[role=dialog]').exists(), 'menu after Escape').toBe(false)
    w.unmount()
  })
})
