// Relative motion in a reference spacecraft's RIC frame: values, history and chart scales.
// A RIC vector is [radial, in-track, cross-track] in metres.
import { dot, norm, ricBasis, sub, toRic, type Vec3 } from './math'
import { drawable, pointNear, pointsBetween, type PathSet } from './paths'
import type { Track } from './track'

/** One spacecraft's RIC position relative to the reference at sim time `t`. */
export interface RelPoint {
  t: number
  ric: Vec3
}

/** Another spacecraft as seen from the reference: now, and over the history window. */
export interface Relative {
  index: number
  name: string
  color: string
  ric: Vec3
  range: number
  /** Range rate, m/s; positive when opening. */
  rate: number
  /** Oldest first, ending at the current point; empty for a spacecraft left out. */
  path: RelPoint[]
}

/** Spacecraft `k` relative to `ref` at `t`: RIC position, range and range rate. */
export function relativeNow(track: Track, ref: number, k: number, t: number): Omit<RelPoint, 't'> & { range: number; rate: number } {
  const a = track.state(ref, t)
  const b = track.state(k, t)
  const rho = sub(b.r, a.r)
  const range = norm(rho)
  return { ric: toRic(ricBasis(a.r, a.v), rho), range, rate: range > 0 ? dot(rho, sub(b.v, a.v)) / range : 0 }
}

/** Spacecraft `k` relative to `ref` at held row `i`, from the recorded states. */
export function relativeAtRow(track: Track, ref: number, k: number, i: number): Vec3 {
  const a = track.stateAt(ref, i)
  return toRic(ricBasis(a.r, a.v), sub(track.stateAt(k, i).r, a.r))
}

/**
 * Spacecraft `k` relative to `ref` from `t0` to `t`: the RIC path set's kept steps, the
 * held rows past its end, and the exact point now. Empty until a matching set arrives.
 */
export function relativeHistory(track: Track, set: PathSet | null, ref: number, k: number, t0: number, t: number): RelPoint[] {
  if (!set || set.query.frame !== 'ric' || set.query.ref !== ref || !drawable(set, track, t0, t)) return []
  const exact = (at: number) => relativeNow(track, ref, k, at).ric
  const out: RelPoint[] = []
  const first = pointNear(set, track, k, t0, exact)
  if (first) out.push({ t: t0, ric: first })
  for (const { t: at, p } of pointsBetween(set, track, k, t0, t, (i) => relativeAtRow(track, ref, k, i))) out.push({ t: at, ric: p })
  out.push({ t, ric: exact(t) })
  return out
}

/** Every spacecraft but `ref`, with history from the RIC path set for those `shown` accepts. */
export function relativeTo(
  track: Track,
  set: PathSet | null,
  ref: number,
  t: number,
  history: number,
  colors: string[],
  shown: (k: number) => boolean,
): Relative[] {
  const from = Math.max(t - history, track.start ?? t)
  return track.header.spacecraft.flatMap((name, k) => {
    if (k === ref) return []
    const now = relativeNow(track, ref, k, t)
    return [
      {
        index: k,
        name,
        color: colors[k % colors.length],
        ...now,
        path: shown(k) ? relativeHistory(track, set, ref, k, from, t) : [],
      },
    ]
  })
}

/** About `count` round tick values covering `[lo, hi]`. */
export function niceTicks(lo: number, hi: number, count = 6): number[] {
  if (!(hi > lo)) return [lo]
  const raw = (hi - lo) / Math.max(1, count)
  const magnitude = 10 ** Math.floor(Math.log10(raw))
  const step = ([1, 2, 2.5, 5, 10].find((m) => m * magnitude >= raw) ?? 10) * magnitude
  const out: number[] = []
  for (let v = Math.ceil(lo / step) * step; v <= hi + step * 1e-9; v += step) out.push(Math.abs(v) < step * 1e-9 ? 0 : v)
  return out
}

/** A symmetric round limit at least 15% beyond `extent`, never below 1 m. */
export function roundLimit(extent: number): number {
  const raw = Math.max(extent, 1) * 1.15
  const magnitude = 10 ** Math.floor(Math.log10(raw))
  return ([1, 2, 2.5, 5, 10].find((m) => m * magnitude >= raw) ?? 10) * magnitude
}

/** A distance in metres or kilometres, signed. */
export function formatDistance(meters: number): string {
  const a = Math.abs(meters)
  if (a >= 10_000) return `${(meters / 1000).toFixed(1)} km`
  if (a >= 1000) return `${(meters / 1000).toFixed(2)} km`
  if (a >= 10) return `${meters.toFixed(1)} m`
  return `${meters.toFixed(2)} m`
}

/** A tick label: kilometres once the axis spans 2 km, else metres. */
export function tickLabel(value: number, limit: number): string {
  if (limit >= 2000) {
    const km = value / 1000
    return `${Number.isInteger(km) ? km : km.toFixed(Math.abs(km) < 10 ? 1 : 0)} km`
  }
  return `${Number.isInteger(value) ? value : value.toFixed(1)} m`
}
