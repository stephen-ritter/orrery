import { describe, expect, it } from 'vitest'
import { formatCrew, parseCrew } from '@/components/run/crew'

describe('crew text', () => {
  it('reads names alone as every spacecraft and name:a,b as those spacecraft', () => {
    expect(parseCrew('ada:chief bob\ncy:chief,deputy', ['chief', 'deputy'])).toEqual({
      crew: { ada: ['chief'], bob: [], cy: ['chief', 'deputy'] },
      error: null,
    })
  })

  it('refuses a spacecraft the scenario does not fly', () => {
    expect(parseCrew('ada:ghost', ['chief']).error).toBe('ada: no spacecraft ghost in this scenario')
  })

  it('refuses an entry with two colons', () => {
    expect(parseCrew('ada:chief:deputy', ['chief', 'deputy']).error).toMatch('not NAME')
  })

  it('writes back what it reads', () => {
    const crew = { ada: ['chief'], bob: [] }
    expect(parseCrew(formatCrew(crew), ['chief']).crew).toEqual(crew)
    expect(formatCrew(undefined)).toBe('')
  })
})
