// Reduced paths from control: per spacecraft, the recorded steps a polyline keeps so every
// recorded step lies within the asked distance of it. Spans the paths do not cover yet are
// filled from the held exact rows.
import { api } from '@/api/client'
import type { PathQuery } from '@/api/types'
import type { Vec3 } from './math'
import type { Track } from './track'

/** One spacecraft's kept vertices: times and positions in the query's frame. */
export interface Path {
  t: Float64Array
  p: Float64Array
}

export interface PathSet {
  query: PathQuery
  /** The recorded time the paths reach: the flight's end when they were fetched. */
  dataEnd: number
  craft: Path[]
  /** Increments with each set, so drawings keyed on it rebuild. */
  id: number
}

let nextId = 1

/** Split a path reply: per spacecraft its vertex count, then `t, x, y, z` per vertex. */
export function decodePaths(values: Float64Array, count: number): Path[] {
  const out: Path[] = []
  let at = 0
  for (let k = 0; k < count; k++) {
    const n = values[at++] ?? 0
    const t = new Float64Array(n)
    const p = new Float64Array(3 * n)
    for (let i = 0; i < n; i++, at += 4) {
      t[i] = values[at]
      p[3 * i] = values[at + 1]
      p[3 * i + 1] = values[at + 2]
      p[3 * i + 2] = values[at + 3]
    }
    out.push({ t, p })
  }
  return out
}

/** Vertex `i` of `path`. */
export const vertex = (path: Path, i: number): Vec3 => [path.p[3 * i], path.p[3 * i + 1], path.p[3 * i + 2]]

/** Index of the first vertex with time above `t`. */
function upper(path: Path, t: number): number {
  let lo = 0
  let hi = path.t.length
  while (lo < hi) {
    const mid = (lo + hi) >> 1
    if (path.t[mid] <= t) lo = mid + 1
    else hi = mid
  }
  return lo
}

/** Indices `[a, b)` of the vertices strictly inside `(t0, t1)`. */
export function inside(path: Path, t0: number, t1: number): [number, number] {
  const a = upper(path, t0)
  let b = upper(path, t1)
  while (b > a && path.t[b - 1] >= t1) b--
  return [a, Math.max(a, b)]
}

/** The path's point at `t`, along the straight line between the vertices around it. */
export function pointAt(path: Path, t: number): Vec3 | null {
  const n = path.t.length
  if (!n) return null
  const b = Math.min(Math.max(upper(path, t), 1), n - 1)
  const a = b - 1
  if (n === 1) return vertex(path, 0)
  const span = path.t[b] - path.t[a]
  const f = span > 0 ? Math.min(Math.max((t - path.t[a]) / span, 0), 1) : 0
  const p = vertex(path, a)
  const q = vertex(path, b)
  return [p[0] + (q[0] - p[0]) * f, p[1] + (q[1] - p[1]) * f, p[2] + (q[2] - p[2]) * f]
}

/** A point of a drawn path and the recorded time it belongs to. */
export interface TimedPoint {
  t: number
  p: Vec3
}

/**
 * Spacecraft `k`'s points over `(t0, t1)`: kept vertices where the set reaches, then the
 * held rows after it. `exactAt(i)` gives held row `i` in the set's frame.
 */
export function pointsBetween(
  set: PathSet,
  track: Track,
  k: number,
  t0: number,
  t1: number,
  exactAt: (i: number) => Vec3,
  maxRows = 4000,
): TimedPoint[] {
  const path = set.craft[k]
  const out: TimedPoint[] = []
  const reach = Math.min(t1, set.dataEnd)
  if (path && reach > t0) {
    const [a, b] = inside(path, t0, reach)
    for (let i = a; i < b; i++) out.push({ t: path.t[i], p: vertex(path, i) })
  }
  const from = Math.max(t0, set.dataEnd)
  if (t1 > from && track.held) {
    // The row at the set's end joins its vertices to the held rows after it.
    const [a, b] = track.between(from > t0 ? from - 1e-9 : from, t1)
    const step = Math.max(1, Math.ceil((b - a) / maxRows))
    for (let i = a; i < b; i += step) out.push({ t: track.rowTime(i), p: exactAt(i) })
  }
  return out
}

/** Seconds past a set's end the held rows may fill before the set no longer covers a window. */
export const FILL_S = 20

/** Whether `set` draws `(t0, t1)` from recorded steps: its own vertices, then held rows. */
export function covers(set: PathSet, track: Track, t0: number, t1: number): boolean {
  if (set.query.since > t0 + 1e-6) return false
  if (t1 <= set.dataEnd + 1e-6) return true
  return t1 - set.dataEnd <= FILL_S && track.holds(set.dataEnd) && track.holds(t1)
}

/** A point at `t`: exact when the held rows bracket it, else on the path. */
export function pointNear(set: PathSet | null, track: Track, k: number, t: number, exact: (t: number) => Vec3): Vec3 | null {
  if (track.holds(t)) return exact(t)
  const path = set?.craft[k]
  return path ? pointAt(path, t) : null
}

/**
 * Whether `set` can draw `(t0, t1)` until one that `covers` it arrives: held rows carry its
 * line past its end, more coarsely beyond FILL_S, so a live view keeps its trails between sets.
 */
export function drawable(set: PathSet, track: Track, t0: number, t1: number): boolean {
  if (set.query.since > t0 + 1e-6) return false
  return t1 <= set.dataEnd + 1e-6 || (track.holds(set.dataEnd) && track.holds(t1))
}

/**
 * Fetch path sets as a view asks for them, one request at a time and no more often than
 * `minMs`. `onLoad` runs when a set arrives.
 */
/** Path sets a feed keeps for reuse. */
const RECENT_SETS = 6

export class PathFeed {
  current: PathSet | null = null
  error: string | null = null
  /** Recent sets, newest first, so returning to a time or view reuses its set. */
  private recent: PathSet[] = []
  private pending = false
  private deferred = false
  private timer = 0
  private askedAt = 0
  private generation = 0

  constructor(
    private readonly base: () => string | null,
    private readonly count: () => number,
    private readonly onLoad: (set: PathSet) => void,
    private readonly poke: () => void,
    private readonly minMs = 300,
  ) {}

  /** Drop the current set, as when the track changes. */
  reset(): void {
    this.current = null
    this.recent = []
    this.generation++
    this.pending = false
    this.deferred = false
  }

  /**
   * Fetch `query` unless the current set `fits`. A request in flight or one sent just now
   * defers it; `poke` runs when a request may go out, so a paused view asks once more.
   */
  want(query: PathQuery, fits: (set: PathSet) => boolean, dataEnd: number): void {
    if (this.current && fits(this.current)) return
    const kept = this.recent.find(fits)
    if (kept) {
      this.current = kept
      this.onLoad(kept)
      return
    }
    const now = performance.now()
    if (this.pending) {
      this.deferred = true
      return
    }
    if (now - this.askedAt < this.minMs) {
      if (!this.timer) this.timer = window.setTimeout(() => ((this.timer = 0), this.poke()), this.minMs - (now - this.askedAt))
      return
    }
    const base = this.base()
    if (!base) return
    this.pending = true
    this.askedAt = now
    const mine = this.generation
    api
      .trackPath(base, query)
      .then((values) => {
        if (mine !== this.generation) return
        this.error = null
        this.current = { query, dataEnd, craft: decodePaths(values, this.count()), id: nextId++ }
        this.recent = [this.current, ...this.recent].slice(0, RECENT_SETS)
        this.onLoad(this.current)
      })
      .catch((err) => (this.error = err instanceof Error ? err.message : String(err)))
      .finally(() => {
        if (mine !== this.generation) return
        this.pending = false
        if (this.deferred) {
          this.deferred = false
          this.poke()
        }
      })
  }
}
