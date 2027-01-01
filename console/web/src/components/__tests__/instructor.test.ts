import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '@/api/client'
import type { GroundCommand, RunComponents, RunRecord, TimelineEvent } from '@/api/types'
import CommandPanel from '@/components/run/CommandPanel.vue'
import { contactState } from '@/components/run/contact'
import EventTimeline from '@/components/run/EventTimeline.vue'
import InstructorPanel from '@/components/run/InstructorPanel.vue'
import LinkModes from '@/components/run/LinkModes.vue'
import {
  activeFaults,
  describeEvent,
  describeScheduled,
  faultCommand,
  parseValue,
  timed,
  uplinkCommand,
} from '@/components/run/instructor'

const RUN = {
  id: '20261217T000000Z-abcdef',
  scenario_id: 'examples/chief',
  stem: 'chief',
  title: null,
  created: '2026-12-17T00:00:00Z',
  status: 'flying',
  options: { duration: 600, pace: 1 },
  vehicles: ['chief'],
  cameras: [],
  firmware: null,
  phases: { flying: '2026-12-17T00:00:10Z' },
  finished: null,
  exit_code: null,
  flight_dir: null,
  flight: null,
  error: null,
} as RunRecord

const COMPONENTS: RunComponents = {
  vehicles: {
    chief: [
      { name: 'rw1', kind: 'wheel', faults: [{ fault: 'fail', unit: null, help: 'no torque' }] },
      {
        name: 'imu',
        kind: 'imu',
        faults: [
          { fault: 'bias', unit: 'rad/s', help: 'adds a rate bias' },
          { fault: 'dropout', unit: null, help: 'repeats the last reading' },
        ],
      },
    ],
  },
  apps: { chief: ['bsk_link', 'fcs', 'sc'] },
}

function applied(kind: string, args: Record<string, unknown>, result: Record<string, unknown> = {}): TimelineEvent {
  return { kind, source: 'instructor', args: { kind, ...args }, result, tick: 1, sim_time_s: 0 }
}

describe('instructor helpers', () => {
  it('keeps faults active until a clear names them', () => {
    const events = [
      applied('fault', { vehicle: 'chief', component: 'rw1', fault: 'fail' }),
      applied('fault', { vehicle: 'chief', component: 'imu', fault: 'bias' }),
      applied('clear', { vehicle: 'chief', component: 'imu' }, { cleared: ['bias'] }),
    ]
    expect(activeFaults(events)).toEqual({ chief: { rw1: ['fail'] } })
  })

  it('reads one number or three, and refuses anything else', () => {
    expect(parseValue('0.02')).toBe(0.02)
    expect(parseValue('1e-4, 0 0')).toEqual([1e-4, 0, 0])
    expect(parseValue('1 2')).toBeNull()
    expect(parseValue('fast')).toBeNull()
  })

  it('sends a value and an app only when given', () => {
    expect(faultCommand('chief', 'rw1', 'fail', null, null)).toEqual({
      kind: 'fault',
      vehicle: 'chief',
      component: 'rw1',
      fault: 'fail',
    })
    expect(faultCommand('chief', 'fsw', 'app_kill', null, 'sc').app).toBe('sc')
  })

  it('describes a conditional event by its condition', () => {
    const text = describeScheduled({
      index: 0,
      fired: false,
      when: { vehicle: 'chief', field: 'rate_dps', op: '<', value: 0.5 },
      action: { kind: 'note', text: 'settled' },
    })
    expect(text).toBe('when chief rate_dps < 0.5: note text settled')
  })
})

describe('InstructorPanel', () => {
  beforeEach(() => setActivePinia(createPinia()))

  it('injects the chosen fault with its value and lists it as active', async () => {
    const inject = vi.spyOn(api, 'inject').mockResolvedValue({ ok: true, tick: 42, sim_time_s: 41 })
    const events = [applied('fault', { vehicle: 'chief', component: 'rw1', fault: 'fail' })]
    const panel = mount(InstructorPanel, { props: { run: RUN, components: COMPONENTS, events } })
    await panel.find('select[aria-label="Component"]').setValue('imu')
    await panel.find('input[aria-label="Fault value"]').setValue('1e-4 0 0')
    await panel.find('button.btn-danger').trigger('click')
    await flushPromises()
    expect(inject).toHaveBeenCalledWith(RUN.id, {
      kind: 'fault',
      vehicle: 'chief',
      component: 'imu',
      fault: 'bias',
      value: [1e-4, 0, 0],
    })
    expect(panel.find('.chip').text()).toContain('rw1 fail')
    expect(panel.emitted('applied')).toHaveLength(1)
  })

  it('clears an active fault by name', async () => {
    const inject = vi.spyOn(api, 'inject').mockResolvedValue({ ok: true, tick: 50, sim_time_s: 49 })
    const events = [applied('fault', { vehicle: 'chief', component: 'rw1', fault: 'fail' })]
    const panel = mount(InstructorPanel, { props: { run: RUN, components: COMPONENTS, events } })
    await panel.find('button[aria-label="Clear rw1 fail"]').trigger('click')
    await flushPromises()
    expect(inject).toHaveBeenCalledWith(RUN.id, { kind: 'clear', vehicle: 'chief', component: 'rw1', fault: 'fail' })
  })
})

const BURN: GroundCommand = {
  app: 'fcs',
  packet: 'FCS_BURN',
  fc: 0,
  command: '',
  fields: [
    { name: 'ForceN', type: 'float', length: 1, states: [], help: 'thrust [N]' },
    { name: 'AxisB', type: 'float', length: 3, states: [], help: 'unit axis' },
  ],
}
const ENABLE: GroundCommand = { app: 'fcs', packet: 'FCS_CMD', fc: 1, command: 'EnableCmd', fields: [] }

describe('commands set for later', () => {
  beforeEach(() => setActivePinia(createPinia()))

  it('wraps a command in its time, and refuses a time that is not above zero', () => {
    const note = { kind: 'note', text: 'x' } as const
    expect(timed(note, { mode: 'now', seconds: 'junk' })).toEqual(note)
    expect(timed(note, { mode: 'in', seconds: '30' })).toEqual({ kind: 'later', in_s: 30, action: note })
    expect(timed(note, { mode: 'at', seconds: '120.5' })).toEqual({ kind: 'later', at: 120.5, action: note })
    for (const seconds of ['', '0', '-5', 'soon']) expect(timed(note, { mode: 'in', seconds })).toBeNull()
  })

  it('builds an uplink only when every field reads as what it holds', () => {
    expect(uplinkCommand('chief', BURN, { ForceN: '2', AxisB: '1 0 0' })?.args).toEqual({ ForceN: 2, AxisB: [1, 0, 0] })
    expect(uplinkCommand('chief', BURN, { ForceN: '', AxisB: '1 0 0' })).toBeNull()
    expect(uplinkCommand('chief', BURN, { ForceN: '2', AxisB: '1 0' })).toBeNull()
    expect(uplinkCommand('chief', ENABLE, {})).toEqual({ kind: 'uplink', vehicle: 'chief', packet: 'FCS_CMD', fc: 1 })
  })

  it('sends the chosen command at the chosen time', async () => {
    vi.spyOn(api, 'commands').mockResolvedValue({ vehicles: { chief: [ENABLE, BURN] } })
    const inject = vi.spyOn(api, 'inject').mockResolvedValue({ ok: true, tick: 5, sim_time_s: 5, id: 'c1', at: 65 })
    const panel = mount(CommandPanel, { props: { run: RUN } })
    await flushPromises()
    await panel.find('select[aria-label="Command"]').setValue('FCS_BURN')
    expect(panel.find('button.btn').attributes('disabled'), 'a blank field can be sent').toBeDefined()
    await panel.find('input[aria-label="ForceN"]').setValue('2')
    await panel.find('input[aria-label="AxisB"]').setValue('1, 0, 0')
    await panel.find('select[aria-label="When"]').setValue('in')
    await panel.find('input[aria-label="Seconds"]').setValue('60')
    await panel.find('button.btn').trigger('click')
    await flushPromises()
    expect(inject).toHaveBeenLastCalledWith(RUN.id, {
      kind: 'later',
      in_s: 60,
      action: { kind: 'uplink', vehicle: 'chief', packet: 'FCS_BURN', fc: 0, args: { ForceN: 2, AxisB: [1, 0, 0] } },
    })
    expect(panel.emitted('applied')).toHaveLength(1)
  })

  it('lists what waits with a cancel button, and only what waits', async () => {
    const inject = vi.spyOn(api, 'inject').mockResolvedValue({ ok: true, tick: 5, sim_time_s: 5 })
    const action = { kind: 'fault', vehicle: 'chief', component: 'rw1', fault: 'fail' }
    const queued = [
      { id: 'c1', at: 60, action, state: 'fired' as const },
      { id: 'c2', at: 90, action, state: 'waiting' as const },
    ]
    const timeline = { events: [], scheduled: [], queued }
    const view = mount(EventTimeline, { props: { timeline, cancelIn: RUN.id } })
    expect(view.findAll('li')).toHaveLength(1)
    await view.find('button[aria-label="Cancel c2"]').trigger('click')
    await flushPromises()
    expect(inject).toHaveBeenLastCalledWith(RUN.id, { kind: 'cancel', id: 'c2' })
    expect(view.find('li').text()).not.toContain('after the run ends')
    await view.setProps({ duration: 80 })
    expect(view.find('li').text()).toContain('after the run ends')
    expect(mount(EventTimeline, { props: { timeline } }).find('button').exists(), 'an observer may cancel').toBe(false)
  })

  it('says why a command that fired was refused, and keeps its fault inactive', () => {
    const { result: _, ...event } = applied('fault', { vehicle: 'chief', component: 'rw1', fault: 'fail' })
    const refused = { ...event, refused: 'no rw1', queued: 'c1' }
    expect(describeEvent(refused)).toBe('chief rw1 fail (refused: no rw1)')
    expect(activeFaults([refused])).toEqual({})
  })
})

describe('contact', () => {
  beforeEach(() => setActivePinia(createPinia()))

  it('tells no station in view from a blocked link, and a one-way link from both', () => {
    expect(contactState(undefined)).toBeNull()
    expect(contactState({ access: null, uplink: true, downlink: true })?.label).toBe('in contact')
    expect(contactState({ access: true, uplink: false, downlink: true })?.label).toBe('telemetry only')
    expect(contactState({ access: false, uplink: false, downlink: false })?.reason).toBe('no ground station in view')
    expect(contactState({ access: true, uplink: false, downlink: false })?.reason).toBe('the link is blocked')
  })

  it('explains the missing telemetry of a spacecraft no station sees', () => {
    const shut = { access: false, uplink: false, downlink: false }
    const view = mount(LinkModes, { props: { run: { ...RUN, contact: { chief: shut } } } })
    expect(view.find('.badge').text()).toBe('out of contact')
    expect(view.find('.notice').text()).toContain('No ground station sees chief')
    const open = { access: true, uplink: true, downlink: true }
    const seen = mount(LinkModes, { props: { run: { ...RUN, contact: { chief: open } } } })
    expect(seen.find('.notice').exists()).toBe(false)
  })
})

describe('EventTimeline', () => {
  beforeEach(() => setActivePinia(createPinia()))

  it('lists applied commands with their tick and source, then pending events', () => {
    const view = mount(EventTimeline, {
      props: {
        timeline: {
          events: [{ ...applied('fault', { vehicle: 'chief', component: 'rw1', fault: 'fail' }), tick: 61 }],
          scheduled: [
            { index: 0, fired: true, at: 60, action: { kind: 'fault' } },
            { index: 1, fired: false, at: 120, action: { kind: 'clear', vehicle: 'chief', component: 'rw1' } },
          ],
        },
      },
    })
    const rows = view.findAll('li')
    expect(rows).toHaveLength(2)
    expect(rows[0].text()).toContain('tick 61')
    expect(rows[0].text()).toContain('chief rw1 fail')
    expect(rows[1].text()).toContain('at 120 s: clear')
  })
})
