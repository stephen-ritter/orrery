import { describe, expect, it } from 'vitest'
import type { FlownManeuver, PredictionSummary } from '@/api/types'
import { compare, flownLine, knowledgeLine, outlook, parseRunTime, when } from '../prediction'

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
