import { describe, expect, it } from 'vitest'
import type { PredictedSafety, Route, RouteResult } from '@/api/types'
import { correctionLines, driftLines, firedLine, goalText, navigationLines, newGoal, routeError, toDraft, toRoute, violationLines, type DraftRoute } from '../route'

const draft = (): DraftRoute => ({
  spacecraft: 'chaser',
  method: 'thrusters',
  depart: 'T+10:00',
  goals: [
    { ...newGoal('station'), position: [0, -1000, 0], holdMin: 5, gate: true, corrections: 2 },
    { ...newGoal('station'), position: [0, -250, 0], at: '1:00:00', gate: true },
  ],
})

describe('a route as typed', () => {
  it('asks for places in metres and times in seconds', () => {
    expect(toRoute(draft())).toEqual({
      spacecraft: 'chaser',
      method: 'thrusters',
      depart_t: 600,
      goals: [
        { kind: 'waypoint', around: 'station', position_m: [0, -1000, 0], t: null, corrections: 2, hold_s: 300, gate: true },
        { kind: 'waypoint', around: 'station', position_m: [0, -250, 0], t: 3600, corrections: 0, hold_s: 0, gate: false },
      ],
    })
  })

  it('names the first thing wrong', () => {
    expect(routeError(draft())).toBeNull()
    const unheld = draft()
    unheld.goals[0].holdMin = 0
    expect(routeError(unheld)).toMatch(/Goal 1: a go\/no-go needs a hold/)
    const itself = draft()
    itself.goals[1].around = 'chaser'
    expect(routeError(itself)).toMatch(/Goal 2: choose another/)
    const late = draft()
    late.goals[1].at = 'soon'
    expect(routeError(late)).toMatch(/Goal 2: write its arrival/)
    expect(routeError({ ...draft(), goals: [] })).toBe('Add a goal.')
  })

  it('reads back what it asked for, and leaves arrivals open for the goals still ahead', () => {
    const route: Route = toRoute(draft())
    expect(toRoute(toDraft(route, 600))).toEqual(route)
    const rest = toDraft(route, 4000, 1, false)
    expect(rest.goals).toHaveLength(1)
    expect([rest.depart, rest.goals[0].at, rest.goals[0].position[1]]).toEqual(['T+1:06:40', '', -250])
  })

  it('starts the next goal nearer than the last', () => {
    expect(newGoal('station', draft().goals[1]).position).toEqual([0, -125, 0])
  })
})

describe('what a route comes to', () => {
  it('says places in words', () => {
    const place = (position_m: [number, number, number]) =>
      goalText({ kind: 'waypoint', around: 'station', position_m, t: null, hold_s: 0, gate: false })
    expect(place([0, -250, 0])).toBe('250 m behind (station)')
    expect(place([-50, 100, 0])).toBe('100 m ahead, 50.0 m below (station)')
  })

  it('says what became of a correction', () => {
    const base = { maneuver: null, t: 60, refused: null, force_n: 10, duration_s: 0.3, role: 'correction' as const, goal: 2 }
    expect(firedLine({ ...base, miss_m: 9 })).toBe('T+1:00 correction to goal 2: sent 10.00 N for 0.30 s, 9.0 m off without it')
    expect(firedLine({ ...base, force_n: null, duration_s: null, skipped: 'too small' })).toBe(
      'T+1:00 correction to goal 2: not flown, too small',
    )
    expect(firedLine({ ...base, miss_m: 9, share: 0.5 })).toMatch(/50% of it to keep the approach rules$/)
    expect(firedLine({ ...base, maneuver: 3, role: 'stop' })).toBe('T+1:00 stop at goal 2: sent 10.00 N for 0.30 s')
    expect(firedLine({ ...base, maneuver: 3, role: undefined })).toBe('T+1:00 burn 3: sent 10.00 N for 0.3 s')
  })

  it('lists when corrections are due, without the stops', () => {
    const result = {
      corrections: [
        { goal: 1, t: 60, role: 'correction' },
        { goal: 1, t: 90, role: 'correction' },
        { goal: 1, t: 120, role: 'stop' },
      ],
    } as RouteResult
    expect(correctionLines(result)).toEqual(['Goal 1: T+1:00, T+1:30'])
  })

  it('says which goals the navigation is too coarse for, and what would help', () => {
    const goal = (miss_m: number, known_m: number, cause: 'growth' | 'navigation' | null) => ({
      foreseen: { miss_m, known_m, allowed_m: 5, cause },
    })
    const result = { goals: [goal(1, 0.9, null), goal(22, 0.9, 'growth'), goal(80, 73, 'navigation'), {}] } as RouteResult
    expect(navigationLines(result)).toEqual([
      'Goal 2: may miss by 22.0 m or more, 5.0 m is allowed. Add corrections, or plan again from the hold before it.',
      'Goal 3: may miss by 80.0 m or more, 5.0 m is allowed. The ground knows its place only to 73.0 m; it needs better relative navigation.',
    ])
  })

  it('lists broken rules and unclear drifts', () => {
    const pair = { spacecraft: 'chaser', around: 'station' }
    const safety: PredictedSafety = {
      rules: [],
      violations: [{ ...pair, rule: 'speed', from: 60, until: 90, at: 70, value: 0.5, limit: 0.2, range_m: 150 }],
      drift: [
        { ...pair, from: 0, until: 60, clear: true, nearest_m: 900 },
        { ...pair, from: 60, until: 120, clear: false, nearest_m: 12 },
      ],
    }
    expect(violationLines(safety)).toEqual(['T+1:00 to T+1:30 chaser closing too fast: 0.50 m/s at 150 m, 0.20 allowed'])
    expect(driftLines(safety)).toEqual(['T+1:00 to T+2:00: drifts to 12.0 m of station'])
  })
})
