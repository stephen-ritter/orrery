import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { effectScope } from 'vue'
import type { BoardLine, LiveSafety, Prediction } from '@/api/types'

const live: { safety: LiveSafety | null; t: number; board: BoardLine[] } = { safety: null, t: 0, board: [] }
vi.mock('@/api/client', () => ({
  api: {
    runSafety: vi.fn(async () => ({ safety: live.safety })),
    gateBoard: vi.fn(async () => ({ t: live.t, gate: {}, board: live.board })),
    decideGate: vi.fn(async () => ({})),
    abortRun: vi.fn(async () => ({ dropped: 2, stopped: true, retreat: { spacecraft: 'chaser', size_mps: 0.1 }, problem: null })),
  },
}))
const { api } = await import('@/api/client')
const { useApproach } = await import('@/composables/useApproach')
const { default: ApproachStatus } = await import('../plans/ApproachStatus.vue')

const plan = {
  id: 'p2',
  flight: { state: 'flying', t: 0, burns: [], gates: [{ goal: 1, t: 100, by: 400, state: 'waiting' }] },
} as unknown as Prediction

function standing(broken: LiveSafety['pairs'][number]['broken'], clear: boolean): LiveSafety {
  return {
    t: live.t,
    pairs: [
      {
        spacecraft: 'chaser',
        around: 'station',
        zone_m: 200,
        approach: null,
        ric_m: [0, -250, 0],
        range_m: 250,
        closing_mps: 0.5,
        limit_mps: 0.2,
        in_corridor: true,
        broken,
        drift: { clear, nearest_m: 40, limit_m: 200, enters_s: 90, leaves: false },
        abort: { spacecraft: 'chaser', size_mps: 0.1, nearest_m: 210 },
      },
    ],
  }
}

async function open(t: number, board: BoardLine[] = []) {
  live.t = t
  live.board = board
  live.safety = standing([], true)
  const changed = vi.fn(async () => {})
  const approach = effectScope().run(() => useApproach(() => 'r1', () => true, () => plan, changed))!
  await flushPromises()
  const panel = mount(ApproachStatus, { props: { approach, canAct: true }, global: { stubs: { teleport: true } } })
  const button = (text: string) => panel.findAll('button').filter((b) => b.text() === text).at(-1)!
  return { approach, panel, button, changed }
}

describe('the live approach', () => {
  beforeEach(() => vi.clearAllMocks())

  it('takes a call only once the hold is reached', async () => {
    const early = await open(50)
    expect(early.approach.alert.value).toBeNull()
    expect(early.button('Go').attributes('disabled')).toBeDefined()
    const held = await open(150)
    expect(held.approach.alert.value).toBe('hold')
    await held.button('Go').trigger('click')
    await flushPromises()
    expect(api.decideGate).toHaveBeenCalledWith('r1', 'p2', 1, 'go')
    expect(held.changed).toHaveBeenCalled()
  })

  it('asks again before a go over a red line', async () => {
    const { panel, button } = await open(150, [{ id: 'fuel', label: 'Fuel', ok: false, value: '0.1 kg' }])
    await button('Go').trigger('click')
    await flushPromises()
    expect(api.decideGate).not.toHaveBeenCalled()
    expect(panel.text()).toContain('Go with red lines')
    await button('Go anyway').trigger('click')
    await flushPromises()
    expect(api.decideGate).toHaveBeenCalledWith('r1', 'p2', 1, 'go')
  })

  it('shows a broken rule, and aborts after a confirmation', async () => {
    const { approach, panel, button } = await open(150)
    live.safety = standing(['speed'], false)
    await approach.look()
    await flushPromises()
    expect(approach.alert.value).toBe('danger')
    expect(panel.text()).toContain('closing too fast')
    expect(panel.text()).toContain('comes within 40.0 m')
    await button('Abort chaser').trigger('click')
    expect(api.abortRun).not.toHaveBeenCalled()
    await flushPromises()
    await button('Abort').trigger('click')
    await flushPromises()
    expect(api.abortRun).toHaveBeenCalledWith('r1', 'chaser')
    expect(panel.text()).toContain('2 burns dropped, the burn stopped, retreating at 0.10 m/s')
  })
})
