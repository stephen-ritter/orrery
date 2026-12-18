import { describe, expect, it } from 'vitest'
import type { Vec3 } from '../math'
import { formatDistance, niceTicks, relativeHistory, relativeNow, relativeTo, roundLimit, tickLabel } from '../relative'
import type { PathSet } from '../paths'
import type { Track } from '../track'
import { header, trackOf } from './fixtures'

const MU = 3.986004418e14
const R0 = 7_000_000
const N = Math.sqrt(MU / R0 ** 3)
/** The deputy leads the chief by this angle on the same circular orbit. */
const LEAD = 1e-3

function circular(t: number, phase: number): number[] {
  const a = N * t + phase
  const speed = N * R0
  return [R0 * Math.cos(a), R0 * Math.sin(a), 0, -speed * Math.sin(a), speed * Math.cos(a), 0, 0, 0, 0]
}

const HEADER = header(['chief', 'deputy', 'third'], 5)
const PHASE = [0, LEAD, -LEAD]

function pair(): Track {
  return trackOf(
    HEADER,
    Array.from({ length: 21 }, (_, i) => i * 5),
    (t, k) => circular(t, PHASE[k]),
  )
}

/** A RIC path set relative to chief, with deputy's vertices every 10 s up to `dataEnd`. */
function ricSet(dataEnd: number): PathSet {
  const times = Array.from({ length: Math.floor(dataEnd / 10) + 1 }, (_, i) => i * 10)
  const p = new Float64Array(times.length * 3).fill(1)
  const empty = { t: new Float64Array(0), p: new Float64Array(0) }
  return {
    query: { frame: 'ric', ref: 0, since: 0, until: dataEnd, tol: 1 },
    dataEnd,
    craft: [empty, { t: Float64Array.from(times), p }, empty],
    id: 1,
  }
}

const close = (got: Vec3, want: Vec3, digits: number) => got.forEach((x, i) => expect(x).toBeCloseTo(want[i], digits))

describe('relative motion', () => {
  it('puts a leading spacecraft ahead in-track, just below, with no range rate', () => {
    const now = relativeNow(pair(), 0, 1, 50)
    close(now.ric, [R0 * (Math.cos(LEAD) - 1), R0 * Math.sin(LEAD), 0], 3)
    expect(now.range).toBeCloseTo(2 * R0 * Math.sin(LEAD / 2), 3)
    expect(Math.abs(now.rate), 'range rate of a co-orbiting spacecraft').toBeLessThan(1e-6)
  })

  it('draws history from the path vertices, then the exact point now', () => {
    const path = relativeHistory(pair(), ricSet(100), 0, 1, 22, 62)
    expect(path.map((p) => p.t)).toEqual([22, 30, 40, 50, 60, 62])
    close(path[path.length - 1].ric, relativeNow(pair(), 0, 1, 62).ric, 6)
  })

  it('fills past the end of the path set from the held rows', () => {
    const path = relativeHistory(pair(), ricSet(50), 0, 1, 22, 62)
    expect(path.map((p) => p.t)).toEqual([22, 30, 40, 50, 55, 60, 62])
  })

  it('keeps drawing a set that ends short while held rows carry it on to now', () => {
    const path = relativeHistory(pair(), ricSet(20), 0, 1, 22, 62)
    expect(path[0].t, 'starts at the window').toBe(22)
    expect(path[path.length - 1].t, 'ends now').toBe(62)
    expect(path.every((p, i) => i === 0 || p.t > path[i - 1].t), 'times in order').toBe(true)
  })

  it('draws nothing from a set that starts late or that held rows cannot carry on to now', () => {
    const late = { ...ricSet(100), query: { ...ricSet(100).query, since: 40 } }
    expect(relativeHistory(pair(), late, 0, 1, 22, 62), 'starts after the window').toEqual([])
    expect(relativeHistory(pair(), ricSet(20), 0, 1, 22, 120), 'now is past the held rows').toEqual([])
  })

  it('draws no history until a RIC set for the reference arrives', () => {
    expect(relativeHistory(pair(), null, 0, 1, 22, 62)).toEqual([])
    expect(relativeHistory(pair(), ricSet(100), 2, 1, 22, 62)).toEqual([])
  })

  it('lists every other spacecraft and draws history only for the shown ones', () => {
    const rel = relativeTo(pair(), ricSet(100), 0, 50, 30, ['#a', '#b'], (k) => k === 1)
    expect(rel.map((r) => r.name)).toEqual(['deputy', 'third'])
    expect(rel[0].path.length).toBeGreaterThan(1)
    expect(rel[1].path).toEqual([])
    expect(rel[1].color).toBe('#a')
  })
})

describe('chart scales', () => {
  it('chooses round ticks that cover the range', () => {
    expect(niceTicks(-1000, 1000, 4)).toEqual([-1000, -500, 0, 500, 1000])
    expect(niceTicks(0, 7, 7)).toEqual([0, 1, 2, 3, 4, 5, 6, 7])
  })

  it('rounds a limit up past the extent', () => {
    expect(roundLimit(17_900)).toBe(25_000)
    expect(roundLimit(0)).toBe(2)
  })

  it('labels distances in the unit that reads best', () => {
    expect(formatDistance(-386.3)).toBe('-386.3 m')
    expect(formatDistance(17_900)).toBe('17.9 km')
    expect(tickLabel(5000, 25_000)).toBe('5 km')
    expect(tickLabel(250, 500)).toBe('250 m')
  })
})
