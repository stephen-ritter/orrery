import { onBeforeUnmount, ref, shallowRef, watch, type Ref } from 'vue'
import { api } from '@/api/client'
import { Track } from './track'

export type TrackSource =
  | { kind: 'run'; id: string }
  | { kind: 'flight'; name: string }
  | { kind: 'prediction'; run: string; id: string }

/** Seconds between checks of a live run's recorded span. */
const LIVE_POLL_MS = 1000

/**
 * Load a run's, flight record's or prediction's track and keep exact rows held around the time shown.
 * Without a source there is no track. `revision` changes whenever rows or the span change, for views that redraw on new data.
 */
export function useTrack(source: Ref<TrackSource | null>) {
  const track = shallowRef<Track | null>(null)
  const live = ref(false)
  const loading = ref(true)
  const error = ref<string | null>(null)
  const revision = ref(0)
  const base = ref<string | null>(null)
  let fetching = false
  let poll = 0
  let generation = 0

  function stopPolling(): void {
    window.clearInterval(poll)
    poll = 0
  }

  async function fetchRows(since: number, until: number, near: number, mine: number): Promise<void> {
    const tr = track.value
    if (!tr || !base.value || fetching) return
    fetching = true
    try {
      const [rows, access] = await Promise.all([
        api.trackRows(base.value, since, until),
        api.trackAccess(base.value, since, until),
      ])
      if (mine !== generation || track.value !== tr) return
      tr.addRows(rows, Math.floor(rows.length / tr.width), near)
      tr.addAccess(access.events)
      revision.value++
    } catch (err) {
      if (mine === generation) error.value = err instanceof Error ? err.message : String(err)
    } finally {
      fetching = false
    }
  }

  /**
   * Keep exact rows held from a little before `t` to well after it, for playback at
   * `rate` sim seconds per wall second. Call it every frame; it asks only when needed.
   */
  function ensure(t: number, rate: number): void {
    const tr = track.value
    if (!tr || !tr.span || fetching) return
    const [first, last] = tr.span
    const ahead = Math.max(20, Math.abs(rate) * 8)
    const behind = Math.max(10, Math.abs(rate) * 2)
    const mine = generation
    if (!tr.holds(t)) void fetchRows(Math.max(first, t - behind), t + ahead, t, mine)
    else if (tr.heldEnd! < Math.min(t + ahead / 2, last)) void fetchRows(tr.heldEnd!, t + ahead, t, mine)
    else if (tr.heldStart! > Math.max(t - behind / 2, first)) void fetchRows(Math.max(first, t - behind), tr.heldStart!, t, mine)
  }

  async function refreshSpan(mine: number): Promise<void> {
    if (!base.value) return
    try {
      const summary = await api.trackSummary(base.value)
      if (mine !== generation) return
      if (!track.value && summary.header) track.value = new Track(summary.header)
      const tr = track.value
      if (tr && summary.span && (tr.span?.[1] !== summary.span[1] || tr.span?.[0] !== summary.span[0])) {
        tr.span = summary.span
        revision.value++
      }
      live.value = summary.live
      if (!summary.live) stopPolling()
    } catch {
      /* the next poll retries */
    }
  }

  async function load(): Promise<void> {
    const mine = ++generation
    stopPolling()
    track.value = null
    error.value = null
    loading.value = true
    fetching = false
    const s = source.value
    if (!s) {
      base.value = null
      loading.value = false
      return
    }
    base.value =
      s.kind === 'run'
        ? api.trackBase('run', s.id)
        : s.kind === 'flight'
          ? api.trackBase('flight', s.name)
          : api.predictionTrackBase(s.run, s.id)
    try {
      const summary = await api.trackSummary(base.value)
      if (mine !== generation) return
      live.value = summary.live
      if (summary.header) {
        const tr = new Track(summary.header)
        tr.span = summary.span
        track.value = tr
        revision.value++
      } else if (!summary.live) error.value = 'This flight recorded no track.'
      if (summary.live) poll = window.setInterval(() => void refreshSpan(mine), LIVE_POLL_MS)
    } catch (err) {
      if (mine === generation) error.value = err instanceof Error ? err.message : String(err)
    } finally {
      if (mine === generation) loading.value = false
    }
  }

  watch(source, () => void load(), { immediate: true, deep: true })
  onBeforeUnmount(() => {
    generation++
    stopPolling()
  })
  return { track, live, loading, error, revision, base, ensure, reload: load }
}
