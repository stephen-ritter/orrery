// What the planner page draws of a prediction: one spacecraft's motion about another as points
// and time series, and the burns, holds, passes and eclipses on the same clock.
import type { PairRules, Prediction, PredictionSummary } from '@/api/types'
import { metres } from './prediction'
import type { Path } from './paths'
import { goalText, type DraftRoute } from './route'

/** One spacecraft relative to another: run time, then radial, in-track and cross-track metres. */
export interface RelPoint {
  t: number
  r: number
  i: number
  c: number
}

export interface Sample {
  t: number
  v: number
}

export const relPoints = (path: Path | null | undefined): RelPoint[] =>
  path ? Array.from(path.t, (t, k) => ({ t, r: path.p[3 * k], i: path.p[3 * k + 1], c: path.p[3 * k + 2] })) : []

export const rangeOf = (p: RelPoint): number => Math.hypot(p.r, p.i, p.c)

export const rangeSeries = (points: RelPoint[]): Sample[] => points.map((p) => ({ t: p.t, v: rangeOf(p) }))

/** The closing speed between each two points, at the middle of the time between them, out to both ends. */
export function closingSeries(points: RelPoint[]): Sample[] {
  const middles = points.slice(1).flatMap((p, k) => {
    const q = points[k]
    const dt = p.t - q.t
    return dt > 0 ? [{ t: (p.t + q.t) / 2, v: (rangeOf(q) - rangeOf(p)) / dt }] : []
  })
  if (!middles.length) return []
  const [first, last] = [middles[0], middles[middles.length - 1]]
  return [{ t: points[0].t, v: first.v }, ...middles, { t: points[points.length - 1].t, v: last.v }]
}

/** The closing speed allowed at a range, or null where no limit holds. */
export function allowedSpeed(pair: PairRules | null, range: number): number | null {
  const held = (pair?.approach?.speed_limit ?? []).filter((l) => range <= l.within_m).map((l) => l.closing_mps)
  return held.length ? Math.min(...held) : null
}

/** The allowed closing speed along the path, as steps; empty stretches have no limit. */
export function limitSteps(pair: PairRules | null, points: RelPoint[]): Sample[][] {
  const out: Sample[][] = []
  let last: number | null = null
  for (const p of points) {
    const v = allowedSpeed(pair, rangeOf(p))
    if (v !== null) {
      if (last === null) out.push([])
      else if (last !== v) out[out.length - 1].push({ t: p.t, v: last })
      out[out.length - 1].push({ t: p.t, v })
    }
    last = v
  }
  return out
}

/** The point at `t`, along the line between the points around it; null outside them. */
export function pointNear(points: RelPoint[], t: number): RelPoint | null {
  if (!points.length || t < points[0].t || t > points[points.length - 1].t) return null
  let lo = 0
  let hi = points.length - 1
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1
    if (points[mid].t <= t) lo = mid
    else hi = mid
  }
  const [a, b] = [points[lo], points[hi]]
  const f = b.t > a.t ? (t - a.t) / (b.t - a.t) : 0
  const mix = (x: number, y: number) => x + (y - x) * f
  return { t, r: mix(a.r, b.r), i: mix(a.i, b.i), c: mix(a.c, b.c) }
}

/** A series' value at `t`; null outside it. */
export function valueNear(series: Sample[], t: number): number | null {
  const p = pointNear(
    series.map((s) => ({ t: s.t, r: s.v, i: 0, c: 0 })),
    t,
  )
  return p?.r ?? null
}

/**
 * The pairs a prediction, or a route being written, can be drawn about: the ones with `rules`,
 * then the planned vehicle's.
 */
export function pairsOf(prediction: Prediction | null, craft: string[], rules: PairRules[] = [], draft: DraftRoute | null = null): PairRules[] {
  const pairs: PairRules[] = [...(prediction?.summary?.safety?.rules ?? rules)]
  const add = (spacecraft: string, around: string) => {
    if (spacecraft === around || pairs.some((p) => p.spacecraft === spacecraft && p.around === around)) return
    pairs.push({ spacecraft, around, zone_m: null, approach: null })
  }
  for (const g of draft?.goals ?? []) if (draft && craft.includes(g.around)) add(draft.spacecraft, g.around)
  const flown = prediction?.route?.spacecraft ?? prediction?.plan[0]?.spacecraft
  for (const g of prediction?.route?.goals ?? []) if (flown && 'around' in g) add(flown, g.around)
  const who = flown ?? craft[1]
  if (who) for (const other of craft) add(who, other)
  const written = (p: PairRules) => p.spacecraft === draft?.spacecraft && draft.goals.some((g) => g.around === p.around)
  return draft ? [...pairs.filter(written), ...pairs.filter((p) => !written(p))] : pairs
}

/** A numbered place on the approach view. */
export interface Place {
  n: number
  r: number
  i: number
  c: number
}

export function goalPlaces(prediction: Prediction | null, pair: PairRules | null): Place[] {
  return (prediction?.summary?.route?.goals ?? []).flatMap((g, k) =>
    g.kind === 'waypoint' && g.around === pair?.around
      ? [{ n: k + 1, r: g.position_m[0], i: g.position_m[1], c: g.position_m[2] }]
      : [],
  )
}

/** The waypoints of a route being written, wherever its numbers are readable. */
export function draftPlaces(draft: DraftRoute | null, pair: PairRules | null): Place[] {
  return (draft?.goals ?? []).flatMap((g, k) =>
    g.kind === 'waypoint' && g.around === pair?.around && g.position.every(Number.isFinite)
      ? [{ n: k + 1, r: g.position[0], i: g.position[1], c: g.position[2] }]
      : [],
  )
}

/** A stretch or an instant on the timeline. */
export interface Span {
  from: number
  until: number
  label: string
}

export interface Lane {
  name: string
  kind: 'burn' | 'hold' | 'pass' | 'eclipse' | 'rule'
  spans: Span[]
}

/** Everything timed in a prediction, by lane; lanes with nothing in them are left out. */
export function lanes(summary: PredictionSummary): Lane[] {
  const [t0, t1] = [summary.from.t, summary.until]
  const burns = (summary.maneuvers ?? []).map((m, k) => ({
    from: m.t,
    until: m.t + m.duration_s,
    label: `Burn ${k + 1}, ${m.spacecraft}: ${m.delivered_mps.toFixed(3)} m/s`,
  }))
  const corrections = (summary.route?.corrections ?? [])
    .filter((c) => c.role === 'correction')
    .map((c) => ({ from: c.t, until: c.t, label: `Correction to goal ${c.goal}, if it is needed` }))
  const holds = (summary.route?.goals ?? []).flatMap((g, k) =>
    g.hold_s > 0 ? [{ from: g.arrive_t, until: g.depart_t, label: `${g.gate ? 'Go/no-go' : 'Hold'} at goal ${k + 1}: ${goalText(g)}` }] : [],
  )
  const passes = summary.passes.map((p) => ({ from: p.aos ?? t0, until: p.los ?? t1, label: `${p.spacecraft} over ${p.station}` }))
  const shadows = summary.eclipses
    .filter((e) => e.kind === 'umbra')
    .map((e) => ({ from: e.entry ?? t0, until: e.exit ?? t1, label: `${e.spacecraft} in eclipse` }))
  const broken = (summary.safety?.violations ?? []).map((v) => ({
    from: v.from,
    until: v.until,
    label: `${v.spacecraft} breaks ${{ keep_out: 'the keep-out zone', corridor: 'the corridor', speed: 'the speed limit' }[v.rule]}`,
  }))
  const all: Lane[] = [
    { name: 'Burns', kind: 'burn', spans: burns },
    { name: 'Corrections', kind: 'burn', spans: corrections },
    { name: 'Holds', kind: 'hold', spans: holds },
    { name: 'Rules broken', kind: 'rule', spans: broken },
    { name: 'Passes', kind: 'pass', spans: passes },
    { name: 'Eclipse', kind: 'eclipse', spans: shadows },
  ]
  return all.filter((l) => l.spans.length)
}

export type Tone = 'good' | 'warn' | 'bad' | 'plain'

/** One headline of a plan. */
export interface Verdict {
  label: string
  value: string
  note: string
  tone: Tone
}

/** A prediction's headlines: goals, rules, drift, what the ground knows, Δv. */
export function verdicts(summary: PredictionSummary): Verdict[] {
  const out: Verdict[] = []
  const goals = summary.route?.goals ?? []
  if (goals.length) {
    const met = goals.filter((g) => g.met).length
    const worst = goals.reduce((a, g) => (g.miss / g.tolerance > a.miss / a.tolerance ? g : a))
    const off = worst.unit === 'deg' ? `${worst.miss.toFixed(3)}°` : metres(worst.miss)
    out.push({ label: 'Goals met', value: `${met} of ${goals.length}`, note: `worst is ${off} off`, tone: summary.route!.met ? 'good' : 'bad' })
    const coarse = goals.filter((g) => g.foreseen?.cause)
    const known = goals.filter((g) => g.foreseen)
    if (known.length)
      out.push({
        label: 'With ground errors',
        value: coarse.length ? `${coarse.length} may miss` : 'Holds',
        note: coarse.length ? `up to ${metres(Math.max(...coarse.map((g) => g.foreseen!.miss_m)))} off` : 'within what is allowed',
        tone: coarse.length ? 'warn' : 'good',
      })
  }
  if (summary.safety) {
    const n = summary.safety.violations.length
    out.push({ label: 'Approach rules', value: n ? `${n} broken` : 'Kept', note: n ? 'see the timeline' : 'zone, corridor and speed', tone: n ? 'bad' : 'good' })
    const adrift = summary.safety.drift.filter((d) => !d.clear)
    out.push({
      label: 'If thrust stops',
      value: adrift.length ? 'Not clear' : 'Stays clear',
      note: adrift.length ? `down to ${metres(Math.min(...adrift.map((d) => d.nearest_m)))}` : 'from every point',
      tone: adrift.length ? 'warn' : 'good',
    })
  }
  const flown = summary.maneuvers ?? []
  if (flown.length) {
    const dv = flown.reduce((a, m) => a + m.delivered_mps, 0)
    const fuel = flown.reduce((a, m) => a + (m.fuel_kg ?? 0), 0)
    out.push({ label: 'Total Δv', value: `${dv.toFixed(2)} m/s`, note: `${flown.length} burn${flown.length > 1 ? 's' : ''}${fuel ? `, ${fuel.toFixed(2)} kg` : ''}`, tone: 'plain' })
  }
  const near = summary.closest.reduce<PredictionSummary['closest'][number] | null>((a, c) => (!a || c.range_m < a.range_m ? c : a), null)
  if (near) out.push({ label: 'Closest approach', value: metres(near.range_m), note: `${near.b} to ${near.a}`, tone: 'plain' })
  return out
}


/** Round steps of run time for an axis of about `count` labels. */
export function timeTicks(from: number, until: number, count: number): number[] {
  const span = until - from
  if (!(span > 0)) return []
  const steps = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400]
  const step = steps.find((s) => span / s <= count) ?? 86400 * Math.ceil(span / 86400 / count)
  const out: number[] = []
  for (let t = Math.ceil(from / step) * step; t <= until; t += step) out.push(t)
  return out
}
