import { describe, expect, it } from 'vitest'
import { asPlane, nearestPoint, planeAxes, planeLimits } from '../chart'
import type { Relative } from '../relative'

const craft = (index: number, points: [number, number, number][]): Relative => ({
  index,
  name: `sat${index}`,
  color: '#fff',
  ric: points[points.length - 1],
  range: 0,
  rate: 0,
  path: points.map((ric, i) => ({ t: i * 10, ric })),
})

describe('planeAxes', () => {
  it('puts in-track across I–R and I–C, and cross-track across radial for R–C', () => {
    expect(planeAxes('ir')).toMatchObject({ x: 1, y: 0, xLetter: 'I', yLetter: 'R' })
    expect(planeAxes('ic')).toMatchObject({ x: 1, y: 2, xLetter: 'I', yLetter: 'C' })
    expect(planeAxes('rc')).toMatchObject({ x: 2, y: 0, xName: 'Cross-track', yName: 'Radial' })
  })

  it('reads a plane from a query value and nothing else', () => {
    expect(asPlane('rc')).toBe('rc')
    expect(asPlane('globe')).toBeUndefined()
    expect(asPlane(['ir'])).toBeUndefined()
  })
})

describe('planeLimits', () => {
  it('covers each axis of the plane separately', () => {
    const lim = planeLimits([craft(1, [[30, -900, 5]])], 'ir', false, 400, 400)
    expect(lim.x, 'in-track limit').toBeGreaterThanOrEqual(900)
    expect(lim.y, 'radial limit').toBeGreaterThanOrEqual(30)
    expect(lim.y, 'radial limit').toBeLessThan(100)
  })

  it('covers cross-track across and radial up on R–C', () => {
    const lim = planeLimits([craft(1, [[30, -900, 400]])], 'rc', false, 400, 400)
    expect(lim.x, 'cross-track limit').toBeGreaterThanOrEqual(400)
    expect(lim.x, 'cross-track limit').toBeLessThan(900)
    expect(lim.y, 'radial limit').toBeLessThan(100)
  })

  it('gives both axes the same metres per pixel with equal scale', () => {
    const lim = planeLimits([craft(1, [[30, -900, 5]])], 'ir', true, 600, 300)
    expect(lim.x / 600).toBeCloseTo(lim.y / 300, 9)
    expect(lim.x).toBeGreaterThanOrEqual(900)
  })
})

describe('nearestPoint', () => {
  const series = [
    craft(1, [
      [0, 100, 0],
      [0, 100, 0],
    ]),
    craft(2, [[0, -50, 20]]),
  ]

  it('finds the closest point within the pick radius, in pixels', () => {
    // 2 px per metre: in-track -50 sits 10 px from a cursor at -45.
    const hit = nearestPoint(series, 'ic', -45, 20, 2, -2, 12)
    expect(hit?.series.index).toBe(2)
    expect(hit?.dx).toBeCloseTo(-10)
    expect(nearestPoint(series, 'ic', -40, 20, 2, -2, 12), 'a point 20 px away').toBeNull()
  })

  it('prefers the later of two coincident points', () => {
    expect(nearestPoint(series, 'ir', 100, 0, 1, -1, 5)?.point.t).toBe(10)
  })
})
