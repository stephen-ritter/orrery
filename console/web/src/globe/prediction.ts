// What a forward prediction says comes next, as lines for the Visualize panel.
import type { FlownManeuver, GroundKnowledge, PredictionSummary, Share, SpreadFound } from '@/api/types'
import { formatElapsed } from './time'

/** One line of a prediction's outlook: what happens, to whom, and when in run time. */
export interface Outlook {
  what: string
  who: string
  /** Run time the event starts, or null when it was under way at the snapshot. */
  at: number | null
  /** Run time it ends, or null when it outlasts the prediction. */
  until: number | null
}

/** A run time as `T+…`, or the edge of the prediction it falls past. */
export function when(t: number | null, edge: string): string {
  return t === null ? edge : formatElapsed(t)
}

/** A distance in metres as `m` or `km`. */
function distance(m: number): string {
  return m < 10_000 ? `${m.toFixed(0)} m` : `${(m / 1000).toFixed(1)} km`
}

/**
 * Every pass and umbra in the window, in start order, then each pair's closest approach.
 * Penumbra-only intervals are left out: an umbra always sits inside one.
 */
export function outlook(summary: PredictionSummary): Outlook[] {
  const passes: Outlook[] = summary.passes.map((p) => ({
    what: `pass over ${p.station}`,
    who: p.spacecraft,
    at: p.aos,
    until: p.los,
  }))
  const shadows: Outlook[] = summary.eclipses
    .filter((e) => e.kind === 'umbra')
    .map((e) => ({ what: 'eclipse', who: e.spacecraft, at: e.entry, until: e.exit }))
  const timed = [...passes, ...shadows].sort((a, b) => (a.at ?? -Infinity) - (b.at ?? -Infinity))
  const closest: Outlook[] = summary.closest.map((c) => ({
    what: `closest approach ${distance(c.range_m)}`,
    who: `${c.a} – ${c.b}`,
    at: c.t,
    until: c.t,
  }))
  return [...timed, ...closest]
}

/** A run time typed as seconds, `m:ss` or `h:mm:ss`, with or without `T+`; null if unreadable. */
export function parseRunTime(text: string): number | null {
  const m = /^\s*(?:T\s*\+\s*)?(\d+(?:\.\d+)?(?::\d{1,2}(?:\.\d+)?){0,2})\s*s?\s*$/i.exec(text)
  if (!m) return null
  const parts = m[1].split(':').map(Number)
  if (parts.slice(1).some((p) => p >= 60)) return null
  return parts.reduce((total, p) => total * 60 + p, 0)
}

const ENDED: Record<FlownManeuver['ended'], string> = {
  complete: '',
  fuel: ' · fuel ran out',
  window: ' · cut by the window',
  limit: ' · stopped at the longest burn',
}

/** One flown maneuver as a line: who, when, how, and what it delivered against the plan. */
export function flownLine(m: FlownManeuver): string {
  const how = m.method === 'impulse' ? 'impulse' : `${m.method === 'point' ? 'pointed ' : ''}burn ${m.duration_s.toFixed(1)} s`
  const fuel = m.fuel_kg ? ` · ${m.fuel_kg.toFixed(3)} kg` : ''
  return (
    `${formatElapsed(m.t)} ${m.spacecraft} ${how}: ${m.delivered_mps.toFixed(3)} of ` +
    `${m.planned_mps.toFixed(3)} m/s${fuel}${ENDED[m.ended]}`
  )
}

/** One row of a plan set against its coast. */
export interface Compared {
  what: string
  plan: string
  coast: string
}

/** The plan's closest approaches, Δv and fuel beside the coast's. */
export function compare(plan: PredictionSummary, coast: PredictionSummary): Compared[] {
  const rows: Compared[] = plan.closest.map((c) => {
    const other = coast.closest.find((o) => o.a === c.a && o.b === c.b)
    return {
      what: `closest ${c.a} – ${c.b}`,
      plan: `${distance(c.range_m)} at ${formatElapsed(c.t)}`,
      coast: other ? `${distance(other.range_m)} at ${formatElapsed(other.t)}` : '—',
    }
  })
  const flown = plan.maneuvers ?? []
  const dv = flown.reduce((total, m) => total + m.delivered_mps, 0)
  const fuel = flown.reduce((total, m) => total + (m.fuel_kg ?? 0), 0)
  rows.push({ what: 'Δv delivered', plan: `${dv.toFixed(3)} m/s`, coast: '0 m/s' })
  if (fuel > 0) rows.push({ what: 'fuel used', plan: `${fuel.toFixed(3)} kg`, coast: '0 kg' })
  return rows
}

/** Metres to the precision a close approach needs, or kilometres past 10 km. */
export function metres(m: number): string {
  const size = Math.abs(m)
  if (size >= 10_000) return `${(m / 1000).toFixed(2)} km`
  return `${m.toFixed(size < 1 ? 3 : size < 100 ? 1 : 0)} m`
}

/** One quantity of a spread: the range 90% of the copies are in, about their median. */
export interface Scattered {
  what: string
  low: string
  mid: string
  high: string
}

/** A spread's distances and burns as rows. */
export function scattered(found: SpreadFound): Scattered[] {
  const row = (what: string, share: Share, unit: (v: number) => string): Scattered => ({
    what,
    low: unit(share.p05),
    mid: unit(share.p50),
    high: unit(share.p95),
  })
  return [
    ...found.pairs.flatMap((p) => [
      row(`closest ${p.a} – ${p.b}`, p.closest_m, metres),
      row(`miss at ${formatElapsed(p.t)}`, p.miss_m, metres),
    ]),
    ...(found.goals ?? []).map((g) => row(`off goal ${g.goal} at ${formatElapsed(g.t)}`, g.miss_m, metres)),
    ...found.spacecraft.map((c) => row(`${c.spacecraft} off at the end`, c.end_miss_m, metres)),
    ...found.maneuvers.map((m, i) => row(`burn ${i + 1} ${m.spacecraft}`, m.delivered_mps, (v) => `${v.toFixed(3)} m/s`)),
    ...(found.corrections ?? []).flatMap((c) =>
      c.size_mps
        ? [row(`correction to goal ${c.goal}, in ${c.flown} of ${found.copies}`, c.size_mps, (v) => `${v.toFixed(3)} m/s`)]
        : [],
    ),
  ]
}

/** What a spread says of each keep-out zone. */
export function keptOut(found: SpreadFound): { line: string; entered: boolean }[] {
  return found.keep_out.map((k) => ({
    line: `${k.spacecraft} breaks into the ${metres(k.radius_m)} zone around ${k.around} in ${k.entered} of ${found.copies} copies`,
    entered: k.entered > 0,
  }))
}

/** One spacecraft's state sources, and the ground's numbers that differ from the true ones. */
export function knowledgeLine(known: GroundKnowledge): string {
  const orbit = known.orbit === 'gnss' ? 'GNSS' : known.orbit
  const off = (['mass', 'thrust', 'isp'] as const)
    .filter((k) => known[k] !== 1)
    .map((k) => `${k === 'isp' ? 'Isp' : k} ${known[k] > 1 ? '+' : ''}${((known[k] - 1) * 100).toFixed(1)}%`)
  return [`orbit ${orbit}`, `attitude ${known.attitude}`, `rate ${known.rate}`, ...off].join(', ')
}
