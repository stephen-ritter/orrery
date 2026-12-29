import { describe, expect, it } from 'vitest'
import type { FlownManeuver, PredictionSummary, SpreadFound } from '@/api/types'
import { compare, flownLine, keptOut, knowledgeLine, metres, outlook, parseRunTime, scattered, when } from '../prediction'

const summary: PredictionSummary = {
  from: { tick: 100, t: 100 },
  until: 5500,
  horizon_s: 5400,
  coast: true,
  wall_s: 1.2,
  passes: [
    { station: 'hq', spacecraft: 'chief', aos: 4347.3, los: 5035.3 },
    { station: 'hq', spacecraft: 'deputy', aos: null, los: 200 },
  ],
  eclipses: [
    { spacecraft: 'chief', kind: 'penumbra', entry: 3284, exit: 3293 },
    { spacecraft: 'chief', kind: 'umbra', entry: 3293, exit: 5400 },
  ],
  closest: [{ a: 'chief', b: 'deputy', t: 100, range_m: 2800 }],
}

describe('a prediction outlook', () => {
  it('lists passes and umbras by start, then the closest approach', () => {
    const lines = outlook(summary)
    expect(lines.map((l) => l.what)).toEqual(['pass over hq', 'eclipse', 'pass over hq', 'closest approach 2800 m'])
    expect(lines[0]).toEqual({ what: 'pass over hq', who: 'deputy', at: null, until: 200 })
  })

  it('names the window edge for an event the snapshot or the horizon cuts', () => {
    expect(when(null, 'under way')).toBe('under way')
    expect(when(4347.3, 'x')).toBe('T+1:12:27')
  })

  it('writes long ranges in kilometres', () => {
    const far = outlook({ ...summary, closest: [{ a: 'a', b: 'b', t: 0, range_m: 80_000 }] })
    expect(far.at(-1)?.what).toBe('closest approach 80.0 km')
  })
})

describe('a plan', () => {
  it('reads a run time as seconds, m:ss or h:mm:ss, with or without T+', () => {
    expect(parseRunTime('90')).toBe(90)
    expect(parseRunTime('T+12:30')).toBe(750)
    expect(parseRunTime('t + 1:02:03.5')).toBe(3723.5)
    expect(parseRunTime('12:75')).toBeNull()
    expect(parseRunTime('soon')).toBeNull()
  })

  const burn: FlownManeuver = {
    spacecraft: 'chief',
    t: 720,
    method: 'point',
    planned_mps: 0.374,
    delivered_mps: 0.3735,
    dv_N: [0.07, 0.31, -0.2],
    duration_s: 1.0,
    thrust_n: 60,
    fuel_kg: 0.0602,
    ended: 'fuel',
  }

  it('says what a burn delivered against the plan, and why it ended', () => {
    expect(flownLine(burn)).toBe('T+12:00 chief pointed burn 1.0 s: 0.373 of 0.374 m/s · 0.060 kg · fuel ran out')
    expect(flownLine({ ...burn, method: 'impulse', fuel_kg: 0, ended: 'complete' })).toBe(
      'T+12:00 chief impulse: 0.373 of 0.374 m/s',
    )
  })

  it('sets its closest approach, Δv and fuel beside the coast', () => {
    const plan = { ...summary, maneuvers: [burn], closest: [{ a: 'chief', b: 'deputy', t: 900, range_m: 150 }] }
    expect(compare(plan, summary)).toEqual([
      { what: 'closest chief – deputy', plan: '150 m at T+15:00', coast: '2800 m at T+1:40' },
      { what: 'Δv delivered', plan: '0.373 m/s', coast: '0 m/s' },
      { what: 'fuel used', plan: '0.060 kg', coast: '0 kg' },
    ])
  })
})

describe('what the ground knows', () => {
  it('names each source, and only the numbers that differ from the true ones', () => {
    const known = { orbit: 'gnss', attitude: 'star tracker', rate: 'gyro', mass: 1, thrust: 0.97, isp: 1.012 }
    expect(knowledgeLine(known)).toBe('orbit GNSS, attitude star tracker, rate gyro, thrust -3.0%, Isp +1.2%')
  })
})

describe('a spread', () => {
  const share = (p50: number) => ({ p05: p50 / 2, p50, p95: p50 * 2 })
  const found: SpreadFound = {
    copies: 100,
    seed: 0,
    wall_s: 60,
    spacecraft: [{ spacecraft: 'chief', end_miss_m: share(6000) }],
    pairs: [
      {
        a: 'chief',
        b: 'deputy',
        t: 900,
        range_m: 150,
        closest_m: { ...share(150), min: 60 },
        closest_t: share(900),
        miss_m: share(20),
        miss_ric_m: [],
      },
    ],
    keep_out: [{ around: 'deputy', radius_m: 100, spacecraft: 'chief', entered: 3 }],
    maneuvers: [{ spacecraft: 'chief', t: 600, delivered_mps: share(0.4), cut: 0 }],
    goals: [{ goal: 1, t: 900, miss_m: share(4) }],
    corrections: [
      { goal: 1, t: 800, flown: 60, size_mps: share(0.02) },
      { goal: 1, t: 850, flown: 0, size_mps: null },
    ],
  }

  it('gives each distance and burn the range its copies are in', () => {
    expect(scattered(found)).toEqual([
      { what: 'closest chief – deputy', low: '75.0 m', mid: '150 m', high: '300 m' },
      { what: 'miss at T+15:00', low: '10.0 m', mid: '20.0 m', high: '40.0 m' },
      { what: 'off goal 1 at T+15:00', low: '2.0 m', mid: '4.0 m', high: '8.0 m' },
      { what: 'chief off at the end', low: '3000 m', mid: '6000 m', high: '12.00 km' },
      { what: 'burn 1 chief', low: '0.200 m/s', mid: '0.400 m/s', high: '0.800 m/s' },
      { what: 'correction to goal 1, in 60 of 100', low: '0.010 m/s', mid: '0.020 m/s', high: '0.040 m/s' },
    ])
  })

  it('counts the copies that enter a keep-out zone', () => {
    expect(keptOut(found)).toEqual([
      { line: 'chief breaks into the 100 m zone around deputy in 3 of 100 copies', entered: true },
    ])
  })

  it('writes centimetres near and kilometres far', () => {
    expect([metres(0.0512), metres(-12.34), metres(12_345)]).toEqual(['0.051 m', '-12.3 m', '12.35 km'])
  })
})
