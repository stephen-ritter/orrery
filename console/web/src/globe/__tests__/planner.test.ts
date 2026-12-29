import { describe, expect, it } from 'vitest'
import type { PairRules, Prediction, PredictionSummary } from '@/api/types'
import { allowedSpeed, closingSeries, draftPlaces, goalPlaces, lanes, limitSteps, pairsOf, pointNear, relPoints, timeTicks, valueNear, verdicts } from '../planner'
import { newGoal } from '../route'

const rules = {
  spacecraft: 'chaser',
  around: 'station',
  zone_m: 200,
  approach: { axis: [0, -1, 0], frame: 'ric', half_angle_deg: 15, radius_m: 5, length_m: 500, contact_m: 20, drift_s: 5400, speed_limit: [{ within_m: 1000, closing_mps: 1 }, { within_m: 200, closing_mps: 0.2 }] },
} as PairRules
const at = (t: number, i: number) => ({ t, r: 0, i, c: 0 })
const goal = (n: number, extra: object = {}) => ({
  kind: 'waypoint', around: 'station', position_m: [0, -100 * n, 0], hold_s: 0, gate: false, arrive_t: 100 * n, depart_t: 100 * n, hops: 1, miss: 1, tolerance: 5, unit: 'm', met: true, ...extra,
})
function summary(extra: object = {}): PredictionSummary {
  return { from: { tick: 0, t: 0 }, until: 1000, horizon_s: 1000, coast: false, wall_s: 1, passes: [], eclipses: [], closest: [], ...extra } as unknown as PredictionSummary
}

describe('a relative path', () => {
  it('reads each vertex as radial, in-track and cross-track', () => {
    const path = { t: Float64Array.of(1, 2), p: Float64Array.of(1, 2, 3, 4, 5, 6) }
    expect(relPoints(path)).toEqual([{ t: 1, r: 1, i: 2, c: 3 }, { t: 2, r: 4, i: 5, c: 6 }])
    expect(relPoints(null)).toEqual([])
  })
  it('closes at a positive speed as the range falls, out to both ends', () => {
    expect(closingSeries([at(0, -100), at(10, -90), at(20, -95)])).toEqual([
      { t: 0, v: 1 },
      { t: 5, v: 1 },
      { t: 15, v: -0.5 },
      { t: 20, v: -0.5 },
    ])
    expect(closingSeries([at(0, -100)])).toEqual([])
  })
  it('is read between its points and nowhere outside them', () => {
    const points = [at(0, 0), at(10, 100), at(20, 100)]
    expect(pointNear(points, 5)?.i).toBe(50)
    expect(pointNear(points, 21)).toBeNull()
    expect(valueNear([{ t: 0, v: 1 }, { t: 4, v: 3 }], 1)).toBe(1.5)
  })
})

describe('the speed limit', () => {
  it('is the tightest that holds at a range', () => {
    expect([1500, 900, 150].map((r) => allowedSpeed(rules, r))).toEqual([null, 1, 0.2])
    expect(allowedSpeed(null, 10)).toBeNull()
  })
  it('steps down along the path and starts where it first holds', () => {
    expect(limitSteps(rules, [at(0, -2000), at(1, -900), at(2, -150)])).toEqual([[{ t: 1, v: 1 }, { t: 2, v: 1 }, { t: 2, v: 0.2 }]])
  })
})

describe('what a plan is drawn about', () => {
  const plan = { route: { spacecraft: 'chaser', goals: [goal(1)] }, plan: [], summary: summary({ safety: { rules: [rules], violations: [], drift: [] }, route: { goals: [goal(1), goal(2, { around: 'other' })] } }) } as unknown as Prediction
  it('puts the pair with rules first and names each pair once', () => {
    expect(pairsOf(plan, ['station', 'chaser', 'other']).map((p) => `${p.spacecraft}-${p.around}`)).toEqual(['chaser-station', 'chaser-other'])
  })
  it('puts the pair of a route being written first', () => {
    const draft = { spacecraft: 'other', method: 'thrusters' as const, depart: 'T+1:00', goals: [newGoal('station')] }
    expect(pairsOf(null, ['station', 'chaser', 'other'], [rules], draft)[0]).toMatchObject({ spacecraft: 'other', around: 'station' })
  })
  it('has no pair with one spacecraft', () => expect(pairsOf(null, ['chief'])).toEqual([]))
  it('numbers waypoints by their place in the route', () => {
    expect(goalPlaces(plan, rules)).toEqual([{ n: 1, r: 0, i: -100, c: 0 }])
    const typed = { ...newGoal('station'), position: [0, Number.NaN, 0] as [number, number, number] }
    expect(draftPlaces({ spacecraft: 'chaser', method: 'thrusters', depart: '', goals: [typed, newGoal('station')] }, rules)).toEqual([{ n: 2, r: 0, i: -1000, c: 0 }])
  })
})

describe('the timeline', () => {
  it('leaves out lanes with nothing in them and cuts open passes at the window', () => {
    const got = lanes(summary({ passes: [{ station: 'gs', spacecraft: 'chaser', aos: null, los: 50 }], route: { goals: [goal(1, { hold_s: 60, gate: true, depart_t: 160 })] } }))
    expect(got.map((l) => [l.name, l.spans[0].from, l.spans[0].until])).toEqual([['Holds', 100, 160], ['Passes', 0, 50]])
    expect(got[0].spans[0].label).toContain('Go/no-go at goal 1')
  })
  it('labels round times', () => expect(timeTicks(10, 1000, 4)).toEqual([300, 600, 900]))
})

describe('the headlines', () => {
  it('name the worst goal against its own tolerance', () => {
    const route = { met: false, goals: [goal(1, { miss: 9, tolerance: 100 }), goal(2, { miss: 8, tolerance: 5, met: false })] }
    expect(verdicts(summary({ route }))[0]).toMatchObject({ value: '1 of 2', note: 'worst is 8.0 m off', tone: 'bad' })
  })
  it('warn of a goal the ground cannot hold and of a drift that is not clear', () => {
    const foreseen = { miss_m: 40, known_m: 1, allowed_m: 5, cause: 'growth' }
    const drift = [{ spacecraft: 'chaser', around: 'station', from: 0, until: 9, clear: false, nearest_m: 50 }]
    const got = verdicts(summary({ route: { met: true, goals: [goal(1, { foreseen })] }, safety: { rules: [], violations: [], drift } }))
    expect(got.map((v) => v.tone)).toEqual(['good', 'warn', 'good', 'warn'])
  })
  it('say only the closest approach of a coast', () => {
    expect(verdicts(summary({ closest: [{ a: 'a', b: 'b', t: 1, range_m: 5 }] })).map((v) => v.label)).toEqual(['Closest approach'])
  })
})
