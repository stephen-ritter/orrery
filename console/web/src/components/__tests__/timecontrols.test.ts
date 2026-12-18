import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '@/api/client'
import type { RunRecord } from '@/api/types'
import TimeControls from '@/components/run/TimeControls.vue'
import { currentPace, estimateSimSeconds } from '@/components/run/status'

function record(extra: Partial<RunRecord> = {}): RunRecord {
  return {
    id: '20261217T000000Z-abcdef',
    scenario_id: 'examples/chief',
    stem: 'chief',
    title: null,
    created: '2026-12-17T00:00:00Z',
    status: 'flying',
    options: { duration: 600, pace: 2 },
    vehicles: ['chief'],
    cameras: [],
    firmware: null,
    phases: { flying: '2026-12-17T00:00:10Z' },
    finished: null,
    exit_code: null,
    flight_dir: null,
    flight: null,
    error: null,
    ...extra,
  }
}

const at = (iso: string) => new Date(iso).getTime()

describe('estimateSimSeconds', () => {
  it('counts from the start of flight at the launch pace before any time command', () => {
    expect(estimateSimSeconds(record(), at('2026-12-17T00:00:20Z'))).toBe(20)
  })

  it('stands still while paused', () => {
    const clock = { paused: true, pace: 2, tick: 40, sim_time_s: 40, at: '2026-12-17T00:00:30Z' }
    expect(estimateSimSeconds(record({ clock }), at('2026-12-17T00:05:00Z'))).toBe(40)
  })

  it('advances from the last command at the pace it set', () => {
    const clock = { paused: false, pace: 10, tick: 40, sim_time_s: 40, at: '2026-12-17T00:00:30Z' }
    expect(estimateSimSeconds(record({ clock }), at('2026-12-17T00:00:33Z'))).toBe(70)
  })

  it('has no estimate for an unpaced run', () => {
    const clock = { paused: false, pace: null, tick: 4, sim_time_s: 4, at: '2026-12-17T00:00:30Z' }
    expect(estimateSimSeconds(record({ clock }), at('2026-12-17T00:00:33Z'))).toBeNull()
    expect(currentPace(record({ clock }))).toBeNull()
  })
})

describe('TimeControls', () => {
  beforeEach(() => setActivePinia(createPinia()))

  it('pauses a running flight and offers resume on a paused one', async () => {
    const paused = record({ clock: { paused: true, pace: 2, tick: 7, sim_time_s: 7, at: null } })
    const pause = vi.spyOn(api, 'pauseRun').mockResolvedValue(paused)
    const w = mount(TimeControls, { props: { run: record() } })
    expect(w.find('button').text()).toContain('Pause')
    await w.find('button').trigger('click')
    await vi.waitFor(() => expect(w.emitted('updated')).toBeTruthy())
    expect(pause).toHaveBeenCalledWith(paused.id)
    await w.setProps({ run: paused })
    expect(w.find('button').text()).toContain('Resume')
  })

  it('names what it acts on when given a noun', async () => {
    const w = mount(TimeControls, { props: { run: record(), noun: 'run' } })
    expect(w.find('button').text()).toBe('Pause run')
    expect(w.find('select').attributes('aria-label')).toBe('Pace of the run')
    await w.setProps({ run: record({ clock: { paused: true, pace: 2, tick: 7, sim_time_s: 7, at: null } }) })
    expect(w.find('button').text()).toBe('Resume run')
  })

  it('sends null for the unpaced choice', async () => {
    const setPace = vi.spyOn(api, 'setPace').mockResolvedValue(record())
    const w = mount(TimeControls, { props: { run: record() } })
    await w.find('select').setValue('0')
    await vi.waitFor(() => expect(setPace).toHaveBeenCalledWith(record().id, null))
  })

  it('is disabled outside flight', () => {
    const w = mount(TimeControls, { props: { run: record({ status: 'booting' }) } })
    expect(w.find('button').attributes('disabled')).toBeDefined()
    expect(w.find('select').attributes('disabled')).toBeDefined()
  })
})
