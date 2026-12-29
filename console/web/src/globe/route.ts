// A route as the Plans panel edits it, and what its result says (`sim/route.py`).
import type { ApproachRule, FiredBurn, ManeuverMethod, PredictedSafety, Route, RouteGoal, RouteResult } from '@/api/types'
import { metres, parseRunTime } from './prediction'
import { formatElapsed } from './time'

/** How many correction burns each arc may have. */
export const CORRECTIONS = [0, 1, 2, 3].map((n) => ({ value: n, label: n ? `${n} correction${n > 1 ? 's' : ''}` : 'No corrections' }))

/** The most goals one route may hold. */
export const MAX_GOALS = 10

export const GOALS: { value: RouteGoal['kind']; label: string }[] = [
  { value: 'waypoint', label: 'Waypoint' },
  { value: 'phase', label: 'Along its orbit' },
  { value: 'altitude', label: 'Altitude' },
  { value: 'inclination', label: 'Inclination' },
]

/** One goal as typed; the fields its kind does not use keep their values. */
export interface DraftGoal {
  kind: RouteGoal['kind']
  around: string
  /** Metres, radial, in-track, cross-track. */
  position: [number, number, number]
  /** Run time of arrival, or empty for the best one. */
  at: string
  inTrackKm: number
  revs: number
  altitudeKm: number
  inclinationDeg: number
  holdMin: number
  gate: boolean
  /** Correction burns along each arc of the way. */
  corrections: number
}

export interface DraftRoute {
  spacecraft: string
  method: ManeuverMethod
  depart: string
  goals: DraftGoal[]
}

export function newGoal(around: string, last?: DraftGoal): DraftGoal {
  const behind = last?.kind === 'waypoint' ? Math.round(last.position[1] / 2) : -1000
  return {
    kind: 'waypoint',
    around: last?.around ?? around,
    position: [0, behind, 0],
    at: '',
    inTrackKm: -10,
    revs: 1,
    altitudeKm: 600,
    inclinationDeg: 0,
    holdMin: 0,
    gate: false,
    corrections: last?.corrections ?? 0,
  }
}

/** The first thing wrong with a route as typed, or null. */
export function routeError(draft: DraftRoute): string | null {
  if (parseRunTime(draft.depart) === null) return 'Write the departure as T+m:ss or h:mm:ss.'
  if (!draft.goals.length) return 'Add a goal.'
  for (const [i, g] of draft.goals.entries()) {
    const n = `Goal ${i + 1}`
    const last = i === draft.goals.length - 1
    if ((g.kind === 'waypoint' || g.kind === 'phase') && (!g.around || g.around === draft.spacecraft))
      return `${n}: choose another spacecraft to be near.`
    if (g.kind === 'waypoint' && !g.position.every(Number.isFinite)) return `${n}: give R, I and C in metres.`
    if (g.kind === 'waypoint' && g.at.trim() && parseRunTime(g.at) === null)
      return `${n}: write its arrival as T+m:ss or h:mm:ss, or leave it empty.`
    if (g.kind === 'phase' && !(Number.isFinite(g.inTrackKm) && g.revs >= 1)) return `${n}: give a distance and at least 1 orbit.`
    if (g.kind === 'altitude' && !(g.altitudeKm > 0)) return `${n}: give an altitude above 0 km.`
    if (g.kind === 'inclination' && !(g.inclinationDeg >= 0 && g.inclinationDeg <= 180)) return `${n}: give 0 to 180 degrees.`
    if (!(g.holdMin >= 0)) return `${n}: a hold is 0 minutes or more.`
    if (g.gate && !last && !(g.holdMin > 0)) return `${n}: a go/no-go needs a hold to wait in.`
  }
  return null
}

/** The route a draft asks for; the last goal has nothing after it to hold for a go. */
export function toRoute(draft: DraftRoute): Route {
  const goals = draft.goals.map((g, i): RouteGoal => {
    const stay = { hold_s: g.holdMin * 60, gate: g.gate && i < draft.goals.length - 1 }
    if (g.kind === 'waypoint')
      return { kind: g.kind, around: g.around, position_m: [...g.position], t: g.at.trim() ? parseRunTime(g.at) : null, corrections: g.corrections, ...stay }
    if (g.kind === 'phase') return { kind: g.kind, around: g.around, in_track_m: g.inTrackKm * 1000, revs: g.revs, corrections: g.corrections, ...stay }
    if (g.kind === 'altitude') return { kind: g.kind, altitude_m: g.altitudeKm * 1000, ...stay }
    return { kind: g.kind, inclination_deg: g.inclinationDeg, ...stay }
  })
  return { spacecraft: draft.spacecraft, method: draft.method, depart_t: parseRunTime(draft.depart), goals }
}

/**
 * The draft that asks for `route` again, leaving at `depart`; from goal `first` on, its
 * arrivals are left open when the departure moves.
 */
export function toDraft(route: Route, depart: number, first = 0, keepTimes = true): DraftRoute {
  return {
    spacecraft: route.spacecraft,
    method: route.method,
    depart: formatElapsed(Math.round(depart)),
    goals: route.goals.slice(first).map((g) => ({
      ...newGoal('around' in g ? g.around : ''),
      kind: g.kind,
      holdMin: g.hold_s / 60,
      gate: g.gate,
      corrections: ('corrections' in g && g.corrections) || 0,
      ...(g.kind === 'waypoint'
        ? { position: [...g.position_m] as [number, number, number], at: keepTimes && g.t !== null ? formatElapsed(g.t) : '' }
        : {}),
      ...(g.kind === 'phase' ? { inTrackKm: g.in_track_m / 1000, revs: g.revs } : {}),
      ...(g.kind === 'altitude' ? { altitudeKm: g.altitude_m / 1000 } : {}),
      ...(g.kind === 'inclination' ? { inclinationDeg: g.inclination_deg } : {}),
    })),
  }
}

/** A goal in words. */
export function goalText(g: RouteGoal): string {
  if (g.kind === 'altitude') return `${(g.altitude_m / 1000).toFixed(1)} km altitude`
  if (g.kind === 'inclination') return `${g.inclination_deg.toFixed(2)}° inclination`
  if (g.kind === 'phase')
    return `${metres(Math.abs(g.in_track_m))} ${g.in_track_m < 0 ? 'behind' : 'ahead of'} ${g.around}`
  const [r, i, c] = g.position_m
  const parts = [
    i ? `${metres(Math.abs(i))} ${i < 0 ? 'behind' : 'ahead'}` : '',
    r ? `${metres(Math.abs(r))} ${r < 0 ? 'below' : 'above'}` : '',
    c ? `${metres(Math.abs(c))} to ${c < 0 ? '−C' : '+C'}` : '',
  ].filter(Boolean)
  return parts.length ? `${parts.join(', ')} (${g.around})` : `at ${g.around}`
}

/** One goal as its copy flew it. */
export function reachedLine(g: RouteResult['goals'][number]): string {
  const off = g.unit === 'deg' ? `${g.miss.toFixed(3)}° off` : `${metres(g.miss)} off`
  const hops = g.hops > 1 ? ` in ${g.hops} hops` : ''
  const hold = g.hold_s > 0 ? `, then ${g.gate ? 'go/no-go by' : 'hold to'} ${formatElapsed(g.depart_t)}` : ''
  return `${formatElapsed(g.arrive_t)} ${goalText(g)}${hops}: ${off}${hold}`
}

const ROLES = { departure: 'departure for', correction: 'correction to', stop: 'stop at' }

/** One burn of a flying plan: what was sent, or why nothing was. */
export function firedLine(b: FiredBurn): string {
  const what = b.role ? `${ROLES[b.role]} goal ${b.goal}` : `burn ${b.maneuver}`
  const sent = `sent ${b.force_n?.toFixed(2)} N for ${b.duration_s?.toFixed(b.role ? 2 : 1)} s`
  const why = b.role === 'correction' && b.miss_m != null ? `, ${metres(b.miss_m)} off without it` : ''
  const part = b.share && b.share < 1 ? `, ${Math.round(b.share * 100)}% of it to keep the approach rules` : ''
  const did = b.refused
    ? `refused, ${b.refused}`
    : b.skipped
      ? `not flown, ${b.skipped}`
      : `${sent}${why}${part}${b.problem ? `, as planned: ${b.problem}` : ''}`
  return `${formatElapsed(b.t)} ${what}: ${did}`
}

/** Each goal the ground's navigation cannot be expected to reach, and what would help. */
export function navigationLines(result: RouteResult): string[] {
  return result.goals.flatMap((g, i) => {
    const f = g.foreseen
    if (!f?.cause) return []
    const miss = `Goal ${i + 1}: may miss by ${metres(f.miss_m)} or more, ${metres(f.allowed_m)} is allowed.`
    if (f.cause === 'navigation')
      return [`${miss} The ground knows its place only to ${metres(f.known_m)}; it needs better relative navigation.`]
    return [`${miss} Add corrections, or plan again from the hold before it.`]
  })
}

/** When each goal's corrections are due, as lines. */
export function correctionLines(result: RouteResult): string[] {
  const goals = new Map<number, string[]>()
  for (const c of result.corrections ?? []) {
    if (c.role === 'correction') goals.set(c.goal, [...(goals.get(c.goal) ?? []), formatElapsed(c.t)])
  }
  return [...goals].map(([goal, times]) => `Goal ${goal}: ${times.join(', ')}`)
}

export const RULES: Record<ApproachRule, string> = {
  keep_out: 'inside the keep-out zone',
  corridor: 'outside the corridor',
  speed: 'closing too fast',
}

/** Each stretch in which a prediction breaks a rule, as a line. */
export function violationLines(safety: PredictedSafety): string[] {
  return safety.violations.map((v) => {
    const worst = {
      keep_out: `${metres(v.value)} from ${v.around}, ${metres(v.limit)} allowed`,
      corridor: `${metres(v.value)} off its axis, ${metres(v.limit)} allowed`,
      speed: `${v.value.toFixed(2)} m/s at ${metres(v.range_m)}, ${v.limit.toFixed(2)} allowed`,
    }[v.rule]
    return `${formatElapsed(v.from)} to ${formatElapsed(v.until)} ${v.spacecraft} ${RULES[v.rule]}: ${worst}`
  })
}

/** Each stretch of a prediction from which a drift would not stay clear, as a line. */
export function driftLines(safety: PredictedSafety): string[] {
  return safety.drift
    .filter((d) => !d.clear)
    .map((d) => `${formatElapsed(d.from)} to ${formatElapsed(d.until)}: drifts to ${metres(d.nearest_m)} of ${d.around}`)
}
