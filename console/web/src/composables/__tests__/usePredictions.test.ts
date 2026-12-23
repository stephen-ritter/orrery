import { flushPromises } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { effectScope } from 'vue'
import type { Prediction, PredictionSummary } from '@/api/types'

const listed: Prediction[] = []
vi.mock('@/api/client', () => ({
  api: {
    predictions: vi.fn(async () => ({ predictions: listed.map((p) => ({ ...p })) })),
    deletePrediction: vi.fn(async (_run: string, id: string) => ({
      deleted: [id, ...listed.filter((p) => p.base === id).map((p) => p.id)],
    })),
    predict: vi.fn(),
    flyPlan: vi.fn(async (_run: string, id: string) => {
      const p = listed.find((q) => q.id === id)!
      p.flight = { state: 'flying', t: 70, burns: [{ t: 120, vehicle: 'chief' }] }
      return { ...p }
    }),
    withdrawPlan: vi.fn(async (_run: string, id: string) => {
      const p = listed.find((q) => q.id === id)!
      p.flight = { state: 'withdrawn', t: 70, burns: [{ t: 120, vehicle: 'chief' }], withdrawn: 1 }
      return { ...p }
    }),
    spreadPrediction: vi.fn(async (_run: string, id: string, copies: number) => {
      const p = listed.find((q) => q.id === id)!
      p.spread = { state: 'running', done: 0, copies, found: null, error: null }
      return { ...p }
    }),
    dropSpread: vi.fn(async (_run: string, id: string) => {
      const p = listed.find((q) => q.id === id)!
      p.spread = null
      return { ...p }
    }),
    deviation: vi.fn(async () => ({
      deviation: { t: 80, spacecraft: [{ spacecraft: 'chief', range_m: 3, speed_mps: 0, ric_m: [0, 3, 0] }] },
    })),
  },
}))

const { api } = await import('@/api/client')
const { usePredictions } = await import('../usePredictions')

const summary: PredictionSummary = {
  from: { tick: 60, t: 60 },
  until: 660,
  horizon_s: 600,
  coast: true,
  wall_s: 1,
  passes: [],
  eclipses: [],
  closest: [],
}

function prediction(id: string, base: string | null = null, state: Prediction['state'] = 'done'): Prediction {
  return {
    id,
    state,
    from: { tick: 60, t: 60 },
    base,
    plan: base ? [{ spacecraft: 'chief', t: 120, dv_mps: [0, 0.1, 0], frame: 'ric', method: 'impulse' }] : [],
    summary: state === 'done' ? { ...summary, coast: !base, base } : null,
    error: null,
  }
}

async function load() {
  const scope = effectScope()
  const plans = scope.run(() =>
    usePredictions(
      () => 'r1',
      () => ['chief', 'deputy'],
      () => 1,
    ),
  )!
  await flushPromises()
  return plans
}

describe('a run’s predictions and plans', () => {
  beforeEach(() => {
    listed.splice(0, listed.length, prediction('p1'), prediction('p2', 'p1'), prediction('p3', null, 'running'))
  })

  it('leaves the start to the world unless the truth is asked for', async () => {
    const plans = await load()
    vi.mocked(api.predict).mockResolvedValue(prediction('p4'))
    plans.predictNow()
    await flushPromises()
    expect(api.predict).toHaveBeenLastCalledWith('r1', 5400, undefined, undefined)
    plans.start.value = 'truth'
    plans.predictNow()
    await flushPromises()
    expect(api.predict).toHaveBeenLastCalledWith('r1', 5400, undefined, 'truth')
    vi.mocked(api.predict).mockClear()
  })

  it('steps through only a finished prediction, and draws the coast of a plan stepped through', async () => {
    const plans = await load()
    plans.choice.value = 'p3'
    plans.stepping.value = true
    expect(plans.viewedId.value).toBeNull()
    plans.choice.value = 'p2'
    expect(plans.viewedId.value).toBe('p2')
    expect(plans.overlay.value?.id).toBe('p1')
    plans.stepping.value = false
    expect(plans.overlay.value?.id).toBe('p2')
    plans.choice.value = ''
    expect(plans.stepping.value).toBe(false)
  })

  it('deletes a coast with the plans flown from it', async () => {
    const plans = await load()
    plans.choice.value = 'p1'
    expect(plans.deletedWith.value).toEqual(['p2'])
    await plans.deleteShown()
    expect(api.deletePrediction).toHaveBeenCalledWith('r1', 'p1')
    expect(plans.predictions.value.map((p) => p.id)).toEqual(['p3'])
    expect(plans.shown.value).toBeNull()
  })

  it('starts a plan on the chosen spacecraft, and refuses a time it cannot read', async () => {
    const plans = await load()
    plans.choice.value = 'p1'
    plans.startPlan()
    expect(plans.draftFrom.value).toBe('p1')
    expect(plans.draft.value?.[0]).toMatchObject({ spacecraft: 'deputy', at: 'T+11:00', method: 'impulse' })
    plans.draft.value![0].at = 'soon'
    expect(plans.draftError.value).toMatch(/Maneuver 1: write its time/)
    await plans.predictPlan()
    expect(api.predict).not.toHaveBeenCalled()
  })

  it('flies a spread of the shown prediction and cancels it', async () => {
    const plans = await load()
    plans.choice.value = 'p2'
    plans.copies.value = 50
    await plans.flySpread()
    expect(api.spreadPrediction).toHaveBeenCalledWith('r1', 'p2', 50)
    expect(plans.spreading.value?.id).toBe('p2')
    await plans.dropSpread()
    expect(plans.shown.value?.spread).toBeNull()
    expect(plans.spreading.value).toBeNull()
  })

  it('flies a finished plan on the live run, follows how far the run is from it, and withdraws it', async () => {
    const plans = await load()
    plans.choice.value = 'p1'
    expect(plans.canFly.value).toBe(false)
    plans.choice.value = 'p2'
    expect(plans.canFly.value).toBe(true)
    await plans.commit()
    expect(api.flyPlan).toHaveBeenCalledWith('r1', 'p2')
    expect(plans.flying.value?.id).toBe('p2')
    expect(plans.canFly.value).toBe(false)
    await flushPromises()
    expect(plans.deviation.value?.spacecraft[0].ric_m).toEqual([0, 3, 0])
    await plans.withdraw()
    expect(plans.shown.value?.flight?.state).toBe('withdrawn')
    expect(plans.flying.value).toBeNull()
  })
})
