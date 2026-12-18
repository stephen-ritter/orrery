// Scales and hit-testing for the RIC plane charts; no drawing library involved.
import { roundLimit, type RelPoint, type Relative } from './relative'

export type Plane = 'ir' | 'ic' | 'rc'

/** The RIC planes, in the order the views list them. */
export const PLANES: { value: Plane; label: string; title: string }[] = [
  { value: 'ir', label: 'I–R', title: 'In-track · radial' },
  { value: 'ic', label: 'I–C', title: 'In-track · cross-track' },
  { value: 'rc', label: 'R–C', title: 'Cross-track · radial' },
]

export interface PlaneAxes {
  /** RIC component index (0 radial, 1 in-track, 2 cross-track) across and up. */
  x: number
  y: number
  xName: string
  xLetter: string
  yName: string
  yLetter: string
}

const RADIAL = { name: 'Radial', letter: 'R' }
const IN_TRACK = { name: 'In-track', letter: 'I' }
const CROSS_TRACK = { name: 'Cross-track', letter: 'C' }

/** RIC components on each axis: in-track across for I–R and I–C; cross-track across, radial up for R–C. */
export function planeAxes(plane: Plane): PlaneAxes {
  const [x, y, ix, iy] =
    plane === 'ir' ? [IN_TRACK, RADIAL, 1, 0] : plane === 'ic' ? [IN_TRACK, CROSS_TRACK, 1, 2] : [CROSS_TRACK, RADIAL, 2, 0]
  return { x: ix, y: iy, xName: x.name, xLetter: x.letter, yName: y.name, yLetter: y.letter }
}

/** The plane a query value names, or undefined. */
export function asPlane(value: unknown): Plane | undefined {
  return PLANES.find((p) => p.value === value)?.value
}

/** Symmetric axis limits in metres; `equal` gives both axes the same metres per pixel. */
export function planeLimits(
  series: Relative[],
  plane: Plane,
  equal: boolean,
  plotW: number,
  plotH: number,
): { x: number; y: number } {
  const { x: ix, y: iy } = planeAxes(plane)
  let x = 0
  let y = 0
  for (const s of series)
    for (const p of s.path) {
      x = Math.max(x, Math.abs(p.ric[ix]))
      y = Math.max(y, Math.abs(p.ric[iy]))
    }
  if (!equal || plotW <= 0 || plotH <= 0) return { x: roundLimit(x), y: roundLimit(y) }
  const perPx = Math.max(roundLimit(x) / (plotW / 2), roundLimit(y) / (plotH / 2))
  return { x: (perPx * plotW) / 2, y: (perPx * plotH) / 2 }
}

export interface Hit {
  series: Relative
  point: RelPoint
  /** Pixel offset of the point from the cursor. */
  dx: number
  dy: number
}

/**
 * The plotted point nearest the cursor within `maxPx` pixels. The cursor is `cx, cy` in data
 * units and `sx, sy` are pixels per metre on each axis; ties go to the later point.
 */
export function nearestPoint(
  series: Relative[],
  plane: Plane,
  cx: number,
  cy: number,
  sx: number,
  sy: number,
  maxPx: number,
): Hit | null {
  const { x: ix, y: iy } = planeAxes(plane)
  let best: Hit | null = null
  let bestD = maxPx * maxPx
  for (const s of series)
    for (const p of s.path) {
      const dx = (p.ric[ix] - cx) * sx
      const dy = (p.ric[iy] - cy) * sy
      const d = dx * dx + dy * dy
      if (d <= bestD) {
        bestD = d
        best = { series: s, point: p, dx, dy }
      }
    }
  return best
}
