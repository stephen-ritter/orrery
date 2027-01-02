import { describe, expect, it } from 'vitest'
import { durationFor, launchPlanText } from '../launchPlan'

describe('the plan a run is launched with', () => {
  it('says what it waits for, which plan flies and why one does not', () => {
    const plan = { of: 'p2', id: null, error: null }
    expect(launchPlanText({ ...plan, state: 'waiting' })).toContain('once the run is up')
    expect(launchPlanText({ ...plan, state: 'working' })).toContain('held at its start')
    expect(launchPlanText({ ...plan, id: 'p1', state: 'flying' })).toBe('Plan p2 from before launch was sent to the run as p1.')
    expect(launchPlanText({ ...plan, state: 'failed', error: 'the run ended first' })).toContain('not flown: the run ended first.')
  })

  it('has a run last at least as long as its plan', () => {
    expect(durationFor(600, null)).toBe(600)
    expect(durationFor(null, null)).toBe(600)
    expect(durationFor(600, 5400.5)).toBe(5401)
    expect(durationFor(9000, 5400)).toBe(9000)
    expect(durationFor(null, 300)).toBe(300)
  })
})
