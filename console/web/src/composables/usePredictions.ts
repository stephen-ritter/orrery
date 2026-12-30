// A run's predictions and plans (`docs/forward-prediction.md`): the list, the one shown, the
// plan being written, and the actions on them. The Plans panel and the views share one.
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { api } from '@/api/client'
import type { Maneuver, ManeuverMethod, PlanDeviation, Prediction, PredictionStart, Route } from '@/api/types'
import { compare, outlook, parseRunTime } from '@/globe/prediction'
import { MAX_GOALS, newGoal, routeError, toDraft, toRoute, type DraftRoute } from '@/globe/route'
import { formatElapsed } from '@/globe/time'

export const HORIZONS = [
  { value: 5400, label: '90 min' },
  { value: 3 * 3600, label: '3 h' },
  { value: 6 * 3600, label: '6 h' },
  { value: 24 * 3600, label: '24 h' },
]
export const METHODS: { value: ManeuverMethod; label: string }[] = [
  { value: 'impulse', label: 'Impulse' },
  { value: 'thrusters', label: 'Thrusters at attitude' },
  { value: 'point', label: 'Point, then burn' },
]
export const STARTS: { value: PredictionStart; label: string }[] = [
  { value: 'estimate', label: 'What the ground knows' },
  { value: 'truth', label: 'Truth, for analysis' },
]
export const FRAMES = [
  { value: 'ric', label: 'RIC' },
  { value: 'inertial', label: 'Inertial' },
]
export const COPIES = [
  { value: 50, label: '50 copies' },
  { value: 100, label: '100 copies' },
  { value: 200, label: '200 copies' },
  { value: 500, label: '500 copies' },
]
/** Milliseconds between looks at a prediction being flown. */
const POLL_MS = 2000
/** Seconds from a snapshot to a route's first burn, for working it out and committing it. */
const LEAD_S = 600
/** The least time before its first burn at which a route made before launch keeps its times. */
const KEEP_LEAD_S = 180
/** The most maneuvers one plan may hold (`sim/maneuvers.py`). */
export const MAX_MANEUVERS = 20

/** A maneuver row in the plan editor: its run time as typed, its Δv as three fields. */
export interface DraftManeuver {
  spacecraft: string
  at: string
  dv: [number, number, number]
  frame: 'ric' | 'inertial'
  method: ManeuverMethod
}

/**
 * The predictions of the run `runId` names, with `craft` its spacecraft and `chosen` the one
 * a new maneuver starts on.
 */
export function usePredictions(runId: () => string | undefined, craft: () => string[], chosen: () => number) {
  const predictions = ref<Prediction[]>([])
  const shownId = ref<string | null>(null)
  /** Whether the views show the shown prediction in place of the live run. */
  const stepping = ref(false)
  const horizon = ref(HORIZONS[0].value)
  const start = ref<PredictionStart>('estimate')
  /** How many copies the next spread flies. */
  const copies = ref(COPIES[1].value)
  const busy = ref(false)
  const error = ref<string | null>(null)
  /** The plan being written, and the prediction whose snapshot it starts from. */
  const draft = ref<DraftManeuver[] | null>(null)
  const draftFrom = ref<string | null>(null)
  /** The route being written, and the prediction whose snapshot it starts from; none: from now. */
  const route = ref<DraftRoute | null>(null)
  const routeFrom = ref<string | null>(null)
  /** How far the live run is from the shown plan once it is flown on the run. */
  const deviation = ref<PlanDeviation | null>(null)
  let poll = 0
  let follow = 0

  const byId = (id: string | null | undefined) => predictions.value.find((p) => p.id === id) ?? null
  const shown = computed(() => byId(shownId.value))
  /** The prediction the views show in place of the live run, once it is done. */
  const viewedId = computed(() => (stepping.value && runId() && shown.value?.state === 'done' ? shownId.value : null))
  const choices = computed(() => [
    { value: '', label: 'None' },
    ...predictions.value.map((p) => ({
      value: p.id,
      label:
        `${p.id} ${p.route ? 'route' : p.plan.length ? `plan of ${p.base ?? 'snapshot'}` : 'coast'} from ${formatElapsed(p.from.t)}` +
        (p.state === 'done' ? '' : ` (${p.state})`),
    })),
  ])
  const choice = computed({
    get: () => shownId.value ?? '',
    set: (id: string) => {
      shownId.value = id || null
      if (!id) stepping.value = false
    },
  })
  const lines = computed(() => (shown.value?.summary ? outlook(shown.value.summary) : []))
  /** The coast the shown plan is compared with, once both are done. */
  const coastOfPlan = computed(() => {
    const base = byId(shown.value?.base)
    return shown.value?.plan.length && base?.summary ? base : null
  })
  const comparison = computed(() =>
    shown.value?.summary && coastOfPlan.value?.summary ? compare(shown.value.summary, coastOfPlan.value.summary) : [],
  )
  /** The prediction drawn dashed: the shown one over the live run, or the coast of a plan stepped through. */
  const overlay = computed(() => {
    const p = viewedId.value ? coastOfPlan.value : shown.value
    return p?.state === 'done' && p.summary ? p : null
  })

  async function refresh(): Promise<void> {
    const id = runId()
    if (!id) return
    try {
      predictions.value = (await api.predictions(id)).predictions
    } catch {
      /* the next look retries */
    }
    if (!predictions.value.some((p) => p.state === 'running' || p.spread?.state === 'running' || p.flight?.state === 'flying')) {
      window.clearInterval(poll)
      poll = 0
    } else if (!poll) poll = window.setInterval(() => void refresh(), POLL_MS)
  }
  watch(
    runId,
    () => {
      predictions.value = []
      shownId.value = null
      stepping.value = false
      draft.value = null
      route.value = null
      void refresh()
    },
    { immediate: true },
  )
  onBeforeUnmount(() => {
    window.clearInterval(poll)
    window.clearInterval(follow)
  })

  /** The plan flying on the live run, if any. */
  const flying = computed(() => predictions.value.find((p) => p.flight?.state === 'flying') ?? null)
  /** Whether the shown prediction is a finished plan the live run can fly now. */
  const canFly = computed(() => {
    const p = shown.value
    return !!p && p.state === 'done' && p.plan.length > 0 && !p.flight && !flying.value
  })

  async function measure(): Promise<void> {
    const id = runId()
    const p = shown.value
    if (!id || !p?.flight) return
    try {
      deviation.value = (await api.deviation(id, p.id)).deviation
    } catch {
      /* the next look retries */
    }
  }
  watch(
    () => (shown.value?.flight ? shown.value.id : null),
    (id) => {
      window.clearInterval(follow)
      follow = 0
      deviation.value = null
      if (!id) return
      void measure()
      follow = window.setInterval(() => void measure(), POLL_MS)
    },
  )

  async function act(make: (id: string, predictionId: string) => Promise<Prediction>): Promise<void> {
    const id = runId()
    const p = shown.value
    if (!id || !p) return
    busy.value = true
    error.value = null
    try {
      const changed = await make(id, p.id)
      predictions.value = predictions.value.map((q) => (q.id === changed.id ? changed : q))
      await refresh()
    } catch (err) {
      error.value = err instanceof Error ? err.message : String(err)
    } finally {
      busy.value = false
    }
  }

  /** The prediction whose spread is being flown, if any; a run flies one at a time. */
  const spreading = computed(() => predictions.value.find((p) => p.spread?.state === 'running') ?? null)

  /** Fly many copies of the shown prediction with what the ground may have wrong. */
  function flySpread(): Promise<void> {
    return act((id, predictionId) => api.spreadPrediction(id, predictionId, copies.value))
  }

  /** Delete the shown prediction's spread, stopping it if it is being flown. */
  function dropSpread(): Promise<void> {
    return act((id, predictionId) => api.dropSpread(id, predictionId))
  }

  /** Schedule the shown plan's burns on the live run as FCS commands. */
  function commit(): Promise<void> {
    return act((id, predictionId) => api.flyPlan(id, predictionId))
  }

  /** Drop the shown plan's burns that have not fired. */
  function withdraw(): Promise<void> {
    return act((id, predictionId) => api.withdrawPlan(id, predictionId))
  }

  async function launch(make: (id: string) => Promise<Prediction>): Promise<boolean> {
    const id = runId()
    if (!id) return false
    busy.value = true
    error.value = null
    try {
      const made = await make(id)
      predictions.value = [...predictions.value.filter((p) => p.id !== made.id), made]
      shownId.value = made.id
      await refresh()
      return true
    } catch (err) {
      error.value = err instanceof Error ? err.message : String(err)
      return false
    } finally {
      busy.value = false
    }
  }

  /**
   * Snapshot the run now and coast a copy `horizon` ahead. The world starts it from the estimate
   * unless told otherwise, and from the truth in a scenario that gives the ground none.
   */
  function predictNow(): void {
    void launch((id) => api.predict(id, horizon.value, undefined, start.value === 'truth' ? 'truth' : undefined))
  }

  /** The plans that go when the shown prediction is deleted. */
  const deletedWith = computed(() => predictions.value.filter((p) => p.base === shownId.value).map((p) => p.id))

  async function deleteShown(): Promise<void> {
    const id = runId()
    const p = shown.value
    if (!id || !p) return
    error.value = null
    try {
      const { deleted } = await api.deletePrediction(id, p.id)
      predictions.value = predictions.value.filter((q) => !deleted.includes(q.id))
      if (draftFrom.value && deleted.includes(draftFrom.value)) draft.value = null
      if (routeFrom.value && deleted.includes(routeFrom.value)) route.value = null
      shownId.value = null
      stepping.value = false
    } catch (err) {
      error.value = err instanceof Error ? err.message : String(err)
    }
  }

  function newManeuver(): DraftManeuver {
    const names = craft()
    const from = byId(draftFrom.value)?.from.t ?? 0
    return {
      spacecraft: names[chosen()] ?? names[0] ?? '',
      at: formatElapsed(Math.round(from + 600)),
      dv: [0, 0.1, 0],
      frame: 'ric',
      method: 'impulse',
    }
  }

  /** Open the editor from the shown prediction: its plan to change, or a first maneuver. */
  function startPlan(): void {
    const p = shown.value
    if (!p) return
    draftFrom.value = p.id
    draft.value = p.plan.length
      ? p.plan.map((m) => ({ spacecraft: m.spacecraft, at: formatElapsed(m.t), dv: [...m.dv_mps], frame: m.frame, method: m.method }))
      : [newManeuver()]
  }

  function addManeuver(): void {
    if (draft.value && draft.value.length < MAX_MANEUVERS) draft.value.push(newManeuver())
  }

  const draftError = computed(() => {
    for (const [i, m] of (draft.value ?? []).entries()) {
      if (parseRunTime(m.at) === null) return `Maneuver ${i + 1}: write its time as T+m:ss or h:mm:ss.`
      if (!m.dv.every(Number.isFinite) || m.dv.every((c) => c === 0)) return `Maneuver ${i + 1}: give it a Δv.`
    }
    return null
  })

  /** Predict the draft from its prediction's snapshot, over that prediction's horizon. */
  async function predictPlan(): Promise<void> {
    const from = byId(draftFrom.value)
    if (!from || !draft.value || draftError.value) return
    const maneuvers: Maneuver[] = draft.value.map((m) => ({
      spacecraft: m.spacecraft,
      t: parseRunTime(m.at)!,
      dv_mps: [...m.dv],
      frame: m.frame,
      method: m.method,
    }))
    const reach = from.summary?.horizon_s ?? horizon.value
    if (await launch((id) => api.predict(id, reach, { from: from.id, maneuvers }))) draft.value = null
  }

  /**
   * Open the route editor from the shown prediction, or from the run now, at `now`, without a
   * finished one.
   */
  function startRoute(now = 0): void {
    const p = shown.value
    const t = p?.summary ? p.from.t : now
    draft.value = null
    routeFrom.value = p?.summary ? p.id : null
    if (p?.route) {
      route.value = toDraft(p.route, Math.max(p.route.depart_t ?? 0, t + (p.summary ? 0 : LEAD_S)))
      return
    }
    const names = craft()
    const spacecraft = names[chosen()] ?? names[0] ?? ''
    const around = names.find((n) => n !== spacecraft) ?? ''
    const goal = around ? newGoal(around) : { ...newGoal(''), kind: 'altitude' as const }
    route.value = { spacecraft, method: 'thrusters', depart: formatElapsed(Math.round(t + LEAD_S)), goals: [goal] }
  }

  /**
   * Open the route editor on what is left of the shown route: the goals after `reached`, from
   * the run as it is at `t`.
   */
  function replan(reached: number, t: number): void {
    const p = shown.value
    if (!p?.route) return
    draft.value = null
    routeFrom.value = null
    route.value = toDraft(p.route, t + LEAD_S, reached, false)
  }

  /** Open the route editor on a route made before launch, to be worked out from the run at `now`. */
  function adopt(made: Route, now: number): void {
    const due = made.depart_t ?? 0
    const kept = due >= now + KEEP_LEAD_S
    draft.value = null
    shownId.value = null
    routeFrom.value = null
    route.value = toDraft(made, kept ? due : now + LEAD_S, 0, kept)
  }

  function addGoal(): void {
    const r = route.value
    if (!r || r.goals.length >= MAX_GOALS) return
    const others = craft().filter((n) => n !== r.spacecraft)
    r.goals.push(newGoal(others[0] ?? '', r.goals.at(-1)))
  }

  const routeProblem = computed(() => (route.value ? routeError(route.value) : null))

  /** Work the route out from its prediction's snapshot, or from a new one. */
  async function predictRoute(): Promise<void> {
    if (!route.value || routeProblem.value) return
    const from = byId(routeFrom.value)
    const asked = toRoute(route.value)
    const plan = from ? { from: from.id, route: asked } : { route: asked }
    const kind = !from && start.value === 'truth' ? ('truth' as const) : undefined
    if (await launch((id) => api.predict(id, Math.max(horizon.value, from?.summary?.horizon_s ?? 0), plan, kind)))
      route.value = null
  }

  return {
    refresh,
    route,
    routeFrom,
    startRoute,
    replan,
    adopt,
    addGoal,
    routeProblem,
    predictRoute,
    predictions,
    shownId,
    shown,
    stepping,
    viewedId,
    choices,
    choice,
    lines,
    coastOfPlan,
    comparison,
    overlay,
    horizon,
    start,
    busy,
    error,
    predictNow,
    deletedWith,
    deleteShown,
    draft,
    draftFrom,
    startPlan,
    addManeuver,
    draftError,
    predictPlan,
    flying,
    canFly,
    commit,
    withdraw,
    deviation,
    copies,
    spreading,
    flySpread,
    dropSpread,
  }
}

export type Predictions = ReturnType<typeof usePredictions>
