// One spacecraft's path about another: as a prediction has it, and as the run has flown it.
import { onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { api } from '@/api/client'
import type { Prediction } from '@/api/types'
import { decodePaths } from '@/globe/paths'
import { relPoints, type RelPoint, type Sample } from '@/globe/planner'

/** Milliseconds between looks at the path the run has flown. */
const POLL_MS = 3000
/** Metres a drawn path may leave the recorded one. */
const TOLERANCE_M = 0.05

export function useRelativePaths(
  runId: () => string,
  prediction: () => Prediction | null,
  craft: () => string[],
  pair: () => { spacecraft: string; around: string } | null,
  now: () => number | null,
) {
  const planned = shallowRef<RelPoint[]>([])
  const flown = shallowRef<RelPoint[]>([])
  /** The vehicle's distance from the central body's centre, for a scenario with one spacecraft [km]. */
  const radius = shallowRef<Sample[]>([])
  const loading = ref(false)
  let ask = 0

  async function between(base: string, since: number, until: number): Promise<RelPoint[]> {
    const names = craft()
    const p = pair()
    if (!p || !(until > since)) return []
    const values = await api.trackPath(base, { frame: 'ric', ref: names.indexOf(p.around), since, until, tol: TOLERANCE_M })
    return relPoints(decodePaths(values, names.length)[names.indexOf(p.spacecraft)])
  }

  const key = () => {
    const p = prediction()
    return [p?.summary ? p.id : null, pair()?.spacecraft, pair()?.around, craft().length].join('|')
  }

  watch(
    key,
    async () => {
      const mine = ++ask
      const p = prediction()
      planned.value = []
      flown.value = []
      radius.value = []
      if (!p?.summary || !craft().length) return
      loading.value = true
      const base = api.predictionTrackBase(runId(), p.id)
      const { from, until } = p.summary
      try {
        if (pair()) {
          const got = await between(base, from.t, until)
          if (mine === ask) planned.value = got
        } else {
          const values = await api.trackPath(base, { frame: 'inertial', ref: 0, since: from.t, until, tol: 100 })
          const points = relPoints(decodePaths(values, craft().length)[0])
          if (mine === ask) radius.value = points.map((q) => ({ t: q.t, v: Math.hypot(q.r, q.i, q.c) / 1000 }))
        }
      } catch {
        /* the page reports a run it cannot read */
      } finally {
        if (mine === ask) loading.value = false
      }
      void look()
    },
    { immediate: true },
  )

  let looking = false
  async function look(): Promise<void> {
    const p = prediction()
    const t = now()
    if (looking || !p?.summary || t === null || !pair()) return
    const mine = ask
    looking = true
    try {
      const got = await between(api.trackBase('run', runId()), p.summary.from.t, Math.min(t, p.summary.until))
      if (mine === ask) flown.value = got
    } catch {
      /* the next look retries */
    } finally {
      looking = false
    }
  }
  const poll = window.setInterval(() => void look(), POLL_MS)
  onBeforeUnmount(() => window.clearInterval(poll))

  return { planned, flown, radius, loading }
}
