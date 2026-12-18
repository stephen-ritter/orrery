import { afterEach, describe, expect, it, vi } from 'vitest'
import { api } from '@/api/client'
import type { PathQuery } from '@/api/types'
import { covers, drawable, PathFeed, type PathSet } from '../paths'
import { header, trackOf } from './fixtures'

const query = (since: number): PathQuery => ({ frame: 'inertial', ref: 0, since, until: since + 100, tol: 1 })
const settle = () => new Promise((resolve) => setTimeout(resolve, 0))

describe('PathFeed', () => {
  afterEach(() => vi.restoreAllMocks())

  it('reuses a recent set that fits instead of fetching it', async () => {
    const fetch = vi.spyOn(api, 'trackPath').mockResolvedValue(new Float64Array([0]))
    const loaded: PathSet[] = []
    const feed = new PathFeed(() => '/base', () => 1, (s) => loaded.push(s), () => {}, 0)
    const from = (since: number) => (s: PathSet) => s.query.since === since
    feed.want(query(0), from(0), 100)
    await settle()
    feed.want(query(500), from(500), 600)
    await settle()
    feed.want(query(0), from(0), 100)
    expect(fetch, 'fetches each window once').toHaveBeenCalledTimes(2)
    expect(feed.current?.query.since, 'the set for the window asked for').toBe(0)
    expect(loaded.map((s) => s.query.since)).toEqual([0, 500, 0])
  })

  it('asks once more after a request in flight finishes', async () => {
    let finish: (v: Float64Array) => void = () => {}
    vi.spyOn(api, 'trackPath').mockImplementation(() => new Promise((resolve) => (finish = resolve)))
    const poke = vi.fn()
    const feed = new PathFeed(() => '/base', () => 1, () => {}, poke, 0)
    feed.want(query(0), () => false, 100)
    feed.want(query(500), () => false, 600)
    expect(poke, 'no retry while the first is in flight').not.toHaveBeenCalled()
    finish(new Float64Array([0]))
    await settle()
    expect(poke, 'retries after the first finishes').toHaveBeenCalledTimes(1)
  })
})

describe('drawable', () => {
  // Rows held every 5 s from 0 to 100 s.
  const track = trackOf(header(['a'], 5), Array.from({ length: 21 }, (_, i) => i * 5), () => [7e6, 0, 0, 0, 7.5e3, 0])
  const set = (since: number, dataEnd: number): PathSet => ({
    query: query(since),
    dataEnd,
    craft: [{ t: Float64Array.of(since, dataEnd), p: new Float64Array(6) }],
    id: 1,
  })

  it('keeps a set that ends short drawable while held rows reach the time asked', () => {
    expect(covers(set(0, 40), track, 10, 90), 'covers 50 s past its end').toBe(false)
    expect(drawable(set(0, 40), track, 10, 90), 'drawable while a covering set loads').toBe(true)
  })

  it('refuses a set that starts late or ends where no held row reaches', () => {
    expect(drawable(set(20, 100), track, 10, 90), 'starts after the window').toBe(false)
    expect(drawable(set(0, 40), track, 10, 130), 'held rows end at 100 s').toBe(false)
  })
})
