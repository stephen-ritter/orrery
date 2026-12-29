<script setup lang="ts">
import {
  ArrowLeft,
  Camera,
  CircleAlert,
  ClipboardList,
  Crosshair,
  LoaderCircle,
  LocateFixed,
  PanelRightClose,
  PanelRightOpen,
  Pause,
  Play,
  Radio,
  Search,
  SkipBack,
  Route,
  X,
} from 'lucide-vue-next'
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, shallowRef, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { api } from '@/api/client'
import type { FrameIndex } from '@/api/types'
import { session } from '@/auth/session'
import DebriefPanel from '@/components/debrief/DebriefPanel.vue'
import PlansPanel from '@/components/plans/PlansPanel.vue'
import { useApproach } from '@/composables/useApproach'
import { usePredictions } from '@/composables/usePredictions'
import AxesLegend from '@/components/globe/AxesLegend.vue'
import CameraPanel, { type CameraFeed } from '@/components/globe/CameraPanel.vue'
import RicChart from '@/components/globe/RicChart.vue'
import RicPlot from '@/components/globe/RicPlot.vue'
import RunChip from '@/components/run/RunChip.vue'
import { formatDuration } from '@/components/run/status'
import SelectBox from '@/components/ui/SelectBox.vue'
import RicReadout from '@/components/globe/RicReadout.vue'
import { useWindowed } from '@/components/ui/windowed'
import { arrowsFor } from '@/globe/arrows'
import { asPlane, PLANES, type Plane } from '@/globe/chart'
import { apply, geodetic, norm } from '@/globe/math'
import { covers, decodePaths, PathFeed, type PathSet } from '@/globe/paths'
import { formatDistance, relativeTo } from '@/globe/relative'
import type { RicHover, RicScene, RicSceneOptions } from '@/globe/ricScene'
import { GlobeScene, SPACECRAFT_COLORS, type EarthStyle, type SceneOptions, type ViewFrame } from '@/globe/scene'
import { epochLabel, formatElapsed } from '@/globe/time'
import { useTrack, type TrackSource } from '@/globe/useTrack'
import { isActive, useRunsStore } from '@/stores/runs'

const props = defineProps<{ id?: string; name?: string }>()

/** The run's predictions and plans, shared by the Plans panel and the views. */
const plans = usePredictions(
  () => props.id,
  () => track.value?.header.spacecraft ?? [],
  () => selected.value ?? 0,
)
/** Whether the Plans panel is open beside the views; `?plan=` opens it on that prediction. */
const plansOpen = ref(false)
const source = computed<TrackSource>(() =>
  props.id && plans.viewedId.value
    ? { kind: 'prediction', run: props.id, id: plans.viewedId.value }
    : props.id
      ? { kind: 'run', id: props.id }
      : { kind: 'flight', name: props.name ?? '' },
)
const back = computed(() => (props.id ? `/runs/${encodeURIComponent(props.id)}` : `/flights/${props.name}`))
const { track, live, loading, error, revision, base, ensure } = useTrack(source)
const runs = useRunsStore()
/** The run shown, kept current by the runs store; null for a flight record. */
const run = computed(() => (props.id ? (runs.runs.find((r) => r.id === props.id) ?? null) : null))
watch(
  () => props.id,
  (id) => {
    if (id && !run.value) void api.run(id).then(runs.upsert, () => undefined)
  },
  { immediate: true },
)
/** The run while it flies or prepares: the top bar shows its state, apart from the view's playback. */
const activeRun = computed(() => (run.value && isActive(run.value.status) ? run.value : null))
const runPaused = computed(() => activeRun.value?.clock?.paused === true)
const craftCount = () => track.value?.header.spacecraft.length ?? 0
/** Trail paths for the globe, in its frame and at half a pixel from its camera. */
const globeFeed = new PathFeed(() => base.value, craftCount, () => (dirty = true), () => (dirty = true))
/** RIC paths for the plots and RIC 3D, relative to the reference. */
const ricPaths = shallowRef<PathSet | null>(null)
const ricFeed = new PathFeed(
  () => base.value,
  craftCount,
  (set) => {
    ricPaths.value = set
    space.value?.setPaths(set)
    dirty = true
  },
  () => (dirty = true),
)
/** Metres per pixel of each RIC plot on screen, by plot. */
const chartScales = reactive(new Map<string, number>())
function onScale(key: string, metresPerPixel: number | null): void {
  if (metresPerPixel === null) chartScales.delete(key)
  else chartScales.set(key, metresPerPixel)
}

// ---- settings, kept between visits ----------------------------------------------------

const STORAGE = 'orrery-globe'
const TRAILS = [
  { label: '10 min', seconds: 600 },
  { label: '30 min', seconds: 1800 },
  { label: '90 min', seconds: 5400 },
  { label: '6 h', seconds: 21600 },
]
const SPEEDS = [1, 10, 60, 300, 1000, 5000]
const saved = (() => {
  try {
    return JSON.parse(localStorage.getItem(STORAGE) ?? '{}') as Partial<
      SceneOptions & { ric: boolean; ricCollapsed: boolean; ricGrid: boolean; equal: boolean; legend: boolean }
    >
  } catch {
    return {}
  }
})()
const options = reactive<SceneOptions>({
  style: saved.style ?? 'dark',
  frame: saved.frame ?? 'fixed',
  trails: saved.trails ?? true,
  labels: saved.labels ?? true,
  stations: saved.stations ?? true,
  hiddenArrows: saved.hiddenArrows ?? [],
  grid: saved.grid ?? true,
  trailSeconds: saved.trailSeconds ?? 5400,
})
const showRic = ref(saved.ric ?? true)
const ricCollapsed = ref(saved.ricCollapsed ?? false)
const showLegend = ref(saved.legend ?? true)
/** Options of the RIC 3D and RIC 2D views. */
const ricOptions = reactive({ grid: saved.ricGrid ?? true, equal: saved.equal ?? false })
/** Spacecraft left out of the RIC panel, plots and frames. */
const ricHidden = ref<number[]>([])
watch(
  [options, showRic, ricCollapsed, ricOptions, showLegend],
  () =>
    localStorage.setItem(
      STORAGE,
      JSON.stringify({
        ...options,
        ric: showRic.value,
        ricCollapsed: ricCollapsed.value,
        ricGrid: ricOptions.grid,
        equal: ricOptions.equal,
        legend: showLegend.value,
      }),
    ),
  { deep: true },
)

// ---- views ----------------------------------------------------------------------------

type View = 'globe' | 'space' | 'ric2d'
const VIEWS: { value: View; label: string; title: string }[] = [
  { value: 'globe', label: 'Globe', title: 'The Earth and every spacecraft (1)' },
  { value: 'space', label: 'RIC 3D', title: 'The formation in 3D around the selected spacecraft, without the Earth (2)' },
  { value: 'ric2d', label: 'RIC 2D', title: 'One RIC plane full screen: I–R, I–C or R–C (3)' },
]
const route = useRoute()
const router = useRouter()
if (typeof route.query.plan === 'string') {
  plans.choice.value = route.query.plan
  plansOpen.value = true
}
const view = computed<View>(() => {
  const asked = route.query.view
  // `?view=ir` and `?view=ic` name a plane of the RIC 2D view.
  if (asPlane(asked)) return 'ric2d'
  return VIEWS.find((v) => v.value === asked)?.value ?? 'globe'
})
/** The plane the RIC 2D view shows. */
const plane = computed<Plane>(() => asPlane(route.query.plane) ?? asPlane(route.query.view) ?? 'ir')
const planeChoice = computed({
  get: () => plane.value,
  set: (next: Plane) => setView('ric2d', next),
})
const multi = computed(() => (track.value?.header.spacecraft.length ?? 0) > 1)
/** The view on screen: the RIC views need a second spacecraft. */
const activeView = computed<View>(() => (multi.value ? view.value : 'globe'))
const planeView = computed(() => (activeView.value === 'ric2d' ? plane.value : null))

/** Show a view; RIC 2D keeps its plane unless given one. */
function setView(next: View, nextPlane?: Plane): void {
  const kept = next === 'ric2d' ? (nextPlane ?? plane.value) : undefined
  void router.replace({ query: { ...route.query, view: next === 'globe' ? undefined : next, plane: kept } })
}

const styles: { value: EarthStyle; label: string }[] = [
  { value: 'dark', label: 'Dark' },
  { value: 'muted', label: 'Muted' },
  { value: 'natural', label: 'Natural' },
]
const frames: { value: ViewFrame; label: string }[] = [
  { value: 'fixed', label: 'Earth-fixed' },
  { value: 'inertial', label: 'Inertial' },
  { value: 'ric', label: 'RIC' },
]
const toggles: { key: 'trails' | 'labels' | 'stations' | 'grid'; label: string }[] = [
  { key: 'trails', label: 'Trails' },
  { key: 'labels', label: 'Labels' },
  { key: 'stations', label: 'Ground stations' },
  { key: 'grid', label: 'Latitude and longitude grid' },
]

// ---- scene ----------------------------------------------------------------------------

const host = ref<HTMLElement | null>(null)
const scene = shallowRef<GlobeScene | null>(null)
const spaceHost = ref<HTMLElement | null>(null)
const space = shallowRef<RicScene | null>(null)
const spaceHover = ref<RicHover | null>(null)
const sceneError = ref<string | null>(null)
const selected = ref<number | null>(0)
const followed = ref<number | null>(null)
const panelOpen = ref(window.innerWidth > 760)

onMounted(() => {
  try {
    if (!host.value) return
    scene.value = new GlobeScene(host.value, options, {
      select: (index) => select(index),
      track: (index) => follow(index),
      error: (message) => (sceneError.value = message),
    })
    if (track.value) adoptTrack()
    loop = requestAnimationFrame(frame)
  } catch (err) {
    sceneError.value = err instanceof Error ? err.message : String(err)
  }
})
onBeforeUnmount(() => {
  cancelAnimationFrame(loop)
  scene.value?.destroy()
  space.value?.destroy()
})

const spaceOptions = (): RicSceneOptions => ({
  trails: options.trails,
  labels: options.labels,
  grid: ricOptions.grid,
  trailSeconds: options.trailSeconds,
})

/** The RIC 3D scene, loaded and made the first time its view opens. */
let opening = false
async function openSpace(): Promise<void> {
  if (space.value || opening || !spaceHost.value || !track.value) return
  opening = true
  try {
    const { RicScene } = await import('@/globe/ricScene')
    if (!spaceHost.value || !track.value) return
    space.value = new RicScene(spaceHost.value, spaceOptions(), SPACECRAFT_COLORS, {
      select: (index) => select(index),
      hover: (h) => (spaceHover.value = h),
      error: (message) => (sceneError.value = message),
    })
    space.value.setTrack(track.value)
    space.value.setPaths(ricPaths.value)
    space.value.setReference(reference.value)
    space.value.setHidden(ricHidden.value)
    dirty = true
  } catch (err) {
    sceneError.value = err instanceof Error ? err.message : String(err)
  } finally {
    opening = false
  }
}

/** The RIC views need a reference, so they select one; RIC 3D also needs its scene. */
async function enterView(next: View): Promise<void> {
  spaceHover.value = null
  if (!track.value) return
  if (next !== 'globe' && selected.value === null) select(reference.value)
  if (next === 'space') {
    await nextTick()
    await openSpace()
  }
  dirty = true
}
watch(activeView, (next) => void enterView(next))

watch([options, ricOptions], () => {
  scene.value?.setOptions(options)
  space.value?.setOptions(spaceOptions())
  dirty = true
})

function select(index: number | null): void {
  selected.value = index
  scene.value?.setSelected(index)
  dirty = true
}

function follow(index: number): void {
  select(index)
  followed.value = index
  scene.value?.follow(index)
  dirty = true
}

function release(): void {
  followed.value = null
  scene.value?.release()
  dirty = true
}

/** Back to the selected spacecraft, or to the whole Earth when none is selected. */
function recenter(): void {
  if (activeView.value === 'space') {
    space.value?.recenter()
    dirty = true
  } else if (selected.value !== null) follow(selected.value)
  else {
    followed.value = null
    scene.value?.showEarth()
    dirty = true
  }
}

// ---- forward prediction and plans: drawing them -----------------------------------------

/** Instructors act on a run in flight; anyone who sees the run sees its plans. */
const canPredict = computed(() => activeRun.value?.status === 'flying' && session.can('instructor'))

/** The live run against its approach rules, and the flying route's holds. */
const approach = useApproach(
  () => props.id,
  () => activeRun.value?.status === 'flying',
  () => plans.flying.value,
  plans.refresh,
)

/** Draw the overlay prediction dashed on the globe, in the frame shown. */
let predictionAsk = 0
watch(
  [() => plans.overlay.value?.id ?? '', () => options.frame, track, scene],
  async () => {
    const mine = ++predictionAsk
    const p = plans.overlay.value
    const frame = options.frame
    const globe = scene.value
    if (!globe) return
    if (!props.id || !p?.summary || frame === 'ric') {
      globe.setPrediction(null, 'fixed')
      dirty = true
      return
    }
    try {
      const values = await api.trackPath(api.predictionTrackBase(props.id, p.id), {
        frame,
        ref: 0,
        since: p.summary.from.t,
        until: p.summary.until,
        tol: 200,
      })
      if (mine !== predictionAsk || scene.value !== globe || !track.value) return
      globe.setPrediction(decodePaths(values, track.value.header.spacecraft.length), frame)
      dirty = true
    } catch (err) {
      if (mine === predictionAsk) plans.error.value = err instanceof Error ? err.message : String(err)
    }
  },
)

// ---- time -----------------------------------------------------------------------------

/** Sim time shown; the frame loop sets the scrubber, so a re-render never moves it. */
const t = ref(0)
const scrubber = ref<HTMLInputElement | null>(null)
const speedOptions = SPEEDS.map((s) => ({ value: s, label: `${s}×` }))
const trailOptions = TRAILS.map((tr) => ({ value: tr.seconds, label: tr.label }))
const planeOptions = PLANES.map((p) => ({ value: p.value, label: `${p.label} · ${p.title}` }))
/** `t` at a few updates a second, for the panels that need not move every frame. */
const slowT = ref(0)
const playing = ref(false)
const speed = ref(60)
const following = ref(false)
let loop = 0
let lastWall = 0
let lastPanel = 0
let dirty = true
/** Sim seconds that arrive per wall second while following a live run. */
let arrivalRate = 0
let lastArrival: { wall: number; end: number } | null = null

const start = computed(() => {
  void revision.value
  return track.value?.start ?? 0
})
const end = computed(() => {
  void revision.value
  return track.value?.end ?? 0
})
const hasSamples = computed(() => {
  void revision.value
  return !!track.value?.span
})
/** How far behind the newest recorded step a live view stays, so its rows have arrived. */
const lag = computed(() => (track.value ? Math.max(3, (track.value.header.sampled_s ?? 0) * 1.5) : 0))
/** Whether the time shown waits for its recorded rows. */
const waiting = ref(false)

function adoptTrack(): void {
  const tr = track.value
  if (!tr || !scene.value) return
  globeFeed.reset()
  ricFeed.reset()
  ricPaths.value = null
  scene.value.setTrack(tr)
  scene.value.setPaths(globeFeed)
  space.value?.setTrack(tr)
  space.value?.setPaths(null)
  scene.value.setSelected(selected.value)
  followed.value = null
  const duration = (tr.end ?? 0) - (tr.start ?? 0)
  speed.value = SPEEDS.find((s) => duration / s <= 180) ?? SPEEDS[SPEEDS.length - 1]
  if (live.value) {
    following.value = true
    t.value = Math.max(tr.start ?? 0, (tr.end ?? 0) - lag.value)
  } else {
    t.value = tr.start ?? 0
    playing.value = false
  }
  dirty = true
}

watch(track, (tr, old) => {
  if (tr && tr !== old) {
    ricHidden.value = []
    adoptTrack()
  }
})

watch(ricHidden, (hidden) => {
  scene.value?.setRicHidden(hidden)
  space.value?.setHidden(hidden)
  dirty = true
})

watch(revision, () => {
  const now = performance.now()
  const e = end.value
  if (lastArrival && e > lastArrival.end) {
    const rate = (e - lastArrival.end) / Math.max((now - lastArrival.wall) / 1000, 1e-3)
    arrivalRate = arrivalRate ? arrivalRate * 0.7 + rate * 0.3 : rate
  }
  lastArrival = { wall: now, end: e }
  dirty = true
})

watch(live, (isLive) => {
  if (!isLive) following.value = false
})

function frame(now: number): void {
  const dt = lastWall ? Math.min((now - lastWall) / 1000, 0.25) : 0
  lastWall = now
  const tr = track.value
  if (tr && tr.span) {
    const before = t.value
    let next = before
    if (following.value && live.value) {
      const target = Math.max(start.value, end.value - lag.value)
      next = Math.min(target, before + dt * arrivalRate + (target - before) * (1 - Math.exp(-dt / 2)))
    } else if (playing.value) {
      next = Math.min(before + dt * speed.value, end.value)
      if (next >= end.value) {
        playing.value = false
        if (live.value) following.value = true
      }
    }
    // Time moves only through recorded rows: playback waits at the last row held.
    if (next !== before && !tr.holds(next) && tr.holds(before)) next = Math.max(before, Math.min(next, tr.heldEnd!))
    t.value = next
    ensure(t.value, playRate())
    scene.value?.setRate(playRate())
    waiting.value = !tr.holds(t.value)
    requestRicPaths(tr)
    if (t.value !== before || dirty) {
      if (activeView.value === 'globe') scene.value?.update(t.value)
      else if (activeView.value === 'space') space.value?.update(t.value)
      dirty = false
    }
    if (scrubber.value) scrubber.value.value = String(t.value)
    if (now - lastPanel > 125) {
      lastPanel = now
      slowT.value = t.value
    }
  }
  loop = requestAnimationFrame(frame)
}

/** Ask for RIC paths fine enough for the plots and RIC 3D on screen. */
function requestRicPaths(tr: NonNullable<typeof track.value>): void {
  if (!multi.value || !tr.span) return
  const scales = [...chartScales.values()].map((s) => s / 2)
  if (activeView.value === 'space' && space.value) scales.push(space.value.tolerance())
  if (!scales.length) return
  const needed = Math.max(1e-4, Math.min(...scales))
  const tol = 2 ** Math.floor(Math.log2(needed))
  const ref = reference.value
  const [first, last] = tr.span
  const now = t.value
  const needStart = Math.max(first, now - options.trailSeconds)
  const fits = (set: PathSet): boolean => {
    const q = set.query
    if (q.frame !== 'ric' || q.ref !== ref || !q.tol || q.tol > needed || q.tol < needed / 4) return false
    return covers(set, tr, needStart, now)
  }
  const margin = Math.min(options.trailSeconds / 2, 300)
  // Ahead by a few seconds of playback, so a set lasts a while at any speed.
  const until = now + Math.min(Math.max(margin, playRate() * 5), 3600)
  ricFeed.want(
    { frame: 'ric', ref, since: Math.max(first, needStart - margin), until, tol },
    fits,
    Math.min(until, last),
  )
}

/** Sim seconds per wall second the time shown moves at now. */
function playRate(): number {
  return following.value ? arrivalRate : playing.value ? speed.value : 0
}

function togglePlay(): void {
  if (following.value) {
    following.value = false
    playing.value = false
    return
  }
  if (!playing.value && t.value >= end.value) t.value = start.value
  playing.value = !playing.value
}

/** Sim seconds the time shown trails the newest recorded step, while not following. */
const behind = computed(() => {
  void revision.value
  return live.value && !following.value ? Math.max(0, end.value - lag.value - slowT.value) : 0
})

const playTitle = computed(() => {
  if (following.value) return 'Stop following live: the view holds still and the run keeps flying (Space)'
  if (playing.value) return live.value ? 'Pause the view; the run keeps flying (Space)' : 'Pause the replay (Space)'
  return live.value ? 'Replay from the time shown; the run is not affected (Space)' : 'Replay from the time shown (Space)'
})

function goLive(): void {
  following.value = true
  playing.value = false
  dirty = true
}

function scrub(event: Event): void {
  t.value = Number((event.target as HTMLInputElement).value)
  following.value = false
  dirty = true
}

/** Move the time shown to `time` on the track's clock, as a scrub does. */
function seek(time: number): void {
  t.value = Math.min(Math.max(time, start.value), end.value)
  following.value = false
  dirty = true
}

/** The debrief of a flight record, open while the URL carries `debrief=1`. */
const debriefOpen = computed(() => !!props.name && route.query.debrief === '1')
function toggleDebrief(): void {
  void router.replace({ query: { ...route.query, debrief: debriefOpen.value ? undefined : '1' } })
}

function rewind(): void {
  t.value = start.value
  following.value = false
  dirty = true
}

function onKey(event: KeyboardEvent): void {
  if ((event.target as HTMLElement).closest('input, select, textarea')) return
  if (event.key === ' ') {
    event.preventDefault()
    togglePlay()
  } else if (event.key === 'Escape') release()
  else if (event.key === 'c') recenter()
  else if (multi.value && /^[1-3]$/.test(event.key)) setView(VIEWS[Number(event.key) - 1].value)
}
onMounted(() => window.addEventListener('keydown', onKey))
onBeforeUnmount(() => window.removeEventListener('keydown', onKey))

// ---- cameras --------------------------------------------------------------------------

/** Whether the camera feeds show beside the views, played on the views' clock. */
const camerasOpen = ref(false)
const cameraIndex = shallowRef<FrameIndex | null>(null)
/** A live run's frame list is refetched this often while the cameras show. */
const CAMERA_REFRESH_MS = 2000
let cameraTimer: number | undefined
async function loadCameras(): Promise<void> {
  try {
    cameraIndex.value = props.id ? await api.runFrames(props.id) : await api.flightFrames(props.name ?? '')
  } catch {
    cameraIndex.value = null
  }
}
watch(
  camerasOpen,
  (open) => {
    window.clearInterval(cameraTimer)
    cameraTimer = undefined
    if (!open) return
    void loadCameras()
    cameraTimer = window.setInterval(() => {
      if (live.value) void loadCameras()
    }, CAMERA_REFRESH_MS)
  },
)
onBeforeUnmount(() => window.clearInterval(cameraTimer))
const cameraFeeds = computed<CameraFeed[]>(() => {
  const cameras = cameraIndex.value?.cameras ?? {}
  const parents = new Map((run.value?.cameras ?? []).map((c) => [String(c.camera_id ?? 1), c.parent]))
  return Object.keys(cameras)
    .sort((a, b) => Number(a) - Number(b))
    .map((id) => ({
      id,
      label: parents.get(id) ? `camera ${id} · ${parents.get(id)}` : `camera ${id}`,
      frames: cameras[id].frames,
    }))
})
const cameraUrl = (frame: string) =>
  props.id ? api.runFrameUrl(props.id, frame) : api.flightFrameUrl(props.name ?? '', frame)

// ---- panels ---------------------------------------------------------------------------

type Row = { name: string; index: number; color: string; altitude: number; speed: number; lat: number; lon: number }
let lastRows: Row[] = []
const rows = computed((): Row[] => {
  void revision.value
  const tr = track.value
  if (!tr || !tr.holds(slowT.value)) return lastRows
  const pfix = tr.pfix(slowT.value)
  return (lastRows = tr.header.spacecraft.map((name, k) => {
    const s = tr.state(k, slowT.value)
    const where = geodetic(apply(pfix, s.r))
    return {
      name,
      index: k,
      color: SPACECRAFT_COLORS[k % SPACECRAFT_COLORS.length],
      altitude: where.alt / 1000,
      speed: norm(s.v) / 1000,
      lat: where.lat,
      lon: where.lon,
    }
  }))
})
const query = ref('')
const visibleRows = computed(() => {
  const q = query.value.trim().toLowerCase()
  return q ? rows.value.filter((r) => r.name.toLowerCase().includes(q)) : rows.value
})
const list = ref<HTMLElement | null>(null)
const { range: listRange, reveal } = useWindowed(list, () => visibleRows.value.length)
const shownRows = computed(() => visibleRows.value.slice(listRange.value.start, listRange.value.end))

function followFirstMatch(): void {
  const first = visibleRows.value[0]
  if (first) follow(first.index)
}

watch(selected, async (index) => {
  await nextTick()
  reveal(visibleRows.value.findIndex((r) => r.index === index))
})

const reference = computed(() => selected.value ?? 0)
const referenceName = computed(() => track.value?.header.spacecraft[reference.value] ?? '')

/** Draw the overlay prediction dashed in the RIC 3D view, about the reference. */
let comparisonAsk = 0
watch(
  [() => plans.overlay.value?.id ?? '', reference, track, space],
  async () => {
    const mine = ++comparisonAsk
    const p = plans.overlay.value
    const view = space.value
    if (!view) return
    if (!props.id || !p?.summary || !track.value) {
      view.setComparison(null)
      return
    }
    try {
      const values = await api.trackPath(api.predictionTrackBase(props.id, p.id), {
        frame: 'ric',
        ref: reference.value,
        since: p.summary.from.t,
        until: p.summary.until,
        tol: 0.5,
      })
      if (mine !== comparisonAsk || space.value !== view || !track.value) return
      view.setComparison(decodePaths(values, track.value.header.spacecraft.length))
      dirty = true
    } catch (err) {
      if (mine === comparisonAsk) plans.error.value = err instanceof Error ? err.message : String(err)
    }
  },
)

/** The arrows the legend lists: those of the selected spacecraft, or the general ones. */
const legendArrows = computed(() => {
  void revision.value
  const tr = track.value
  if (!tr) return []
  return arrowsFor(tr.header, selected.value ?? -1, tr.header.moon)
})
watch(reference, (index) => {
  space.value?.setReference(index)
  dirty = true
})

let lastRelative: ReturnType<typeof relativeTo> = []
/** Every other spacecraft relative to the reference, with history for the shown ones. */
const relative = computed(() => {
  void revision.value
  const tr = track.value
  if (!tr || !multi.value) return []
  if (!tr.holds(slowT.value)) return lastRelative
  const hidden = new Set(ricHidden.value)
  return (lastRelative = relativeTo(tr, ricPaths.value, reference.value, slowT.value, options.trailSeconds, SPACECRAFT_COLORS, (k) => !hidden.has(k)))
})
const relativeShown = computed(() => relative.value.filter((r) => r.path.length))

/** The spacecraft under the cursor in the RIC 3D view, with its values. */
const spaceTip = computed(() => {
  const h = spaceHover.value
  const tr = track.value
  if (!h || !tr) return null
  return {
    ...h,
    name: tr.header.spacecraft[h.index],
    color: SPACECRAFT_COLORS[h.index % SPACECRAFT_COLORS.length],
    isReference: h.index === reference.value,
  }
})

const recenterLabel = computed(() => {
  const names = track.value?.header.spacecraft ?? []
  if (activeView.value === 'space') return `Reframe around ${names[reference.value]}`
  if (selected.value !== null) return `Recenter on ${names[selected.value]}`
  return options.frame === 'ric' ? `Recenter on ${names[reference.value]}` : 'Recenter on the Earth'
})
const elapsed = computed(() => formatElapsed(slowT.value))
const calendar = computed(() => epochLabel(track.value?.header.epoch ?? null, slowT.value))
const title = computed(() => track.value?.header.scenario ?? props.name ?? props.id ?? '')
const frameHint = computed(() => {
  if (options.frame === 'fixed') return 'Trails follow the ground; the Earth stays put.'
  if (options.frame === 'inertial') return 'The camera turns with the stars; trails trace the orbits.'
  return `Centred on ${track.value?.header.spacecraft[reference.value] ?? 'the selected spacecraft'}: up is radial, ahead is in-track. Select another spacecraft to change it.`
})
/** What one recorded row stands for: every dynamics step, or the sample period of a version 1 track. */
const resolution = computed(() => {
  const h = track.value?.header
  if (!h) return ''
  return h.sampled_s ? `samples every ${h.sampled_s} s` : `every dynamics step, ${h.dt_s} s`
})

const fmt = (n: number, digits = 1) => n.toFixed(digits)
const planeTitle = computed(() => PLANES.find((p) => p.value === planeView.value)?.title ?? '')
</script>

<template>
  <div class="globe">
    <div v-show="activeView === 'globe'" ref="host" class="viewport" />
    <div v-show="activeView === 'space'" ref="spaceHost" class="viewport" @mouseleave="spaceHover = null" />

    <div
      v-if="spaceTip && activeView === 'space'"
      class="tip"
      role="tooltip"
      :style="{ left: `${spaceTip.x + 14}px`, top: `${spaceTip.y + 14}px` }"
    >
      <div class="tip-who"><span class="swatch" :style="{ background: spaceTip.color }" />{{ spaceTip.name }}</div>
      <template v-if="spaceTip.isReference">
        <div class="faint tip-when">the reference: every other spacecraft is placed relative to it</div>
      </template>
      <template v-else>
        <div class="faint tip-when">{{ formatElapsed(spaceTip.point.t) }} · relative to {{ referenceName }}</div>
        <dl>
          <dt>R</dt>
          <dd>{{ formatDistance(spaceTip.point.ric[0]) }}</dd>
          <dt>I</dt>
          <dd>{{ formatDistance(spaceTip.point.ric[1]) }}</dd>
          <dt>C</dt>
          <dd>{{ formatDistance(spaceTip.point.ric[2]) }}</dd>
          <dt>Range</dt>
          <dd>{{ formatDistance(norm(spaceTip.point.ric)) }}</dd>
        </dl>
      </template>
    </div>

    <section
      v-if="planeView && track && hasSamples"
      class="stage glass"
      :class="{ wide: !panelOpen }"
      :aria-label="`${planeTitle} relative to ${referenceName}`"
    >
      <div class="stage-head">
        <span class="stage-title">
          RIC 2D
          <SelectBox v-model="planeChoice" class="plane-select" :options="planeOptions" aria-label="RIC plane" />
          relative to <strong>{{ referenceName }}</strong>
        </span>
        <span class="faint">{{ relativeShown.length }} of {{ relative.length }} shown · hover a point for its values</span>
      </div>
      <div class="stage-chart">
        <RicChart
          :series="relativeShown"
          :plane="planeView"
          :reference="referenceName"
          :equal="ricOptions.equal"
          @scale="onScale(`full:${planeView}`, $event)"
        />
      </div>
    </section>

    <header class="topbar glass">
      <RouterLink :to="back" class="btn btn-ghost btn-icon" aria-label="Back"><ArrowLeft /></RouterLink>
      <div class="heading">
        <h1 class="mono">{{ title }}</h1>
        <RunChip v-if="activeRun" :run="activeRun" :can-control="session.can('instructor')" @updated="runs.upsert" />
        <span v-else-if="live" class="badge badge-success"><span class="dot pulse" />live</span>
        <span v-else-if="hasSamples" class="badge">recorded</span>
      </div>
      <div v-if="multi" class="segmented views" role="tablist" aria-label="View">
        <button
          v-for="v in VIEWS"
          :key="v.value"
          role="tab"
          :aria-selected="activeView === v.value"
          :aria-checked="activeView === v.value"
          :title="v.title"
          @click="setView(v.value)"
        >
          {{ v.label }}
        </button>
      </div>
      <div v-if="calendar" class="clock mono" aria-live="off" title="The date and time shown">{{ calendar }}</div>
      <button
        v-if="hasSamples && !planeView"
        class="btn btn-ghost btn-icon"
        :aria-label="recenterLabel"
        :title="`${recenterLabel} (C)`"
        @click="recenter"
      >
        <LocateFixed />
      </button>
      <button
        v-if="name"
        class="btn btn-ghost btn-sm"
        :class="{ active: debriefOpen }"
        :aria-pressed="debriefOpen"
        title="The flight's timeline and plots, synced to the time shown"
        @click="toggleDebrief"
      >
        <ClipboardList />Debrief
      </button>
      <button
        v-if="props.id"
        class="btn btn-ghost btn-sm"
        :class="{ active: plansOpen }"
        :aria-pressed="plansOpen"
        title="Watch the approach, draw a plan and open the planner"
        @click="plansOpen = !plansOpen"
      >
        <Route />Plans
        <span v-if="approach.alert.value === 'danger'" class="flag danger">rules</span>
        <span v-else-if="approach.alert.value === 'hold'" class="flag">go/no-go</span>
      </button>
      <button
        class="btn btn-ghost btn-sm"
        :class="{ active: camerasOpen }"
        :aria-pressed="camerasOpen"
        title="The camera feeds, played on the time shown"
        @click="camerasOpen = !camerasOpen"
      >
        <Camera />Cameras
      </button>
      <button
        class="btn btn-ghost btn-icon"
        :aria-label="panelOpen ? 'Hide the panel' : 'Show the panel'"
        @click="panelOpen = !panelOpen"
      >
        <component :is="panelOpen ? PanelRightClose : PanelRightOpen" />
      </button>
    </header>

    <div v-if="sceneError || error" class="state glass">
      <CircleAlert />
      <span>{{ sceneError ?? error }}</span>
    </div>
    <div v-else-if="loading" class="state glass"><LoaderCircle class="spin" />Loading the track…</div>
    <div v-else-if="!hasSamples && live" class="state glass">
      <LoaderCircle class="spin" />Waiting for the world to record its first sample…
    </div>

    <aside v-if="panelOpen && track" class="panel glass" :class="{ wide: activeView !== 'globe' }">
      <section>
        <div class="panel-title">
          Spacecraft
          <span v-if="query" class="faint count">{{ visibleRows.length }} of {{ rows.length }}</span>
        </div>
        <label class="search">
          <Search />
          <input
            v-model="query"
            type="search"
            placeholder="Find a spacecraft"
            aria-label="Find a spacecraft"
            @keydown.enter="followFirstMatch"
            @keydown.esc.stop="query = ''"
          />
          <button v-if="query" class="clear" aria-label="Clear the search" @click="query = ''"><X /></button>
        </label>
        <ul ref="list" class="craft" aria-label="Spacecraft">
          <li v-if="!visibleRows.length" class="none faint">No spacecraft match “{{ query }}”.</li>
          <li v-if="listRange.top" class="spacer" aria-hidden="true" :style="{ height: `${listRange.top}px` }" />
          <li
            v-for="r in shownRows"
            :key="r.index"
            data-row
            :data-index="r.index"
            :class="{ on: selected === r.index }"
            tabindex="0"
            @click="select(r.index)"
            @dblclick="follow(r.index)"
            @keydown.enter="follow(r.index)"
          >
            <span class="swatch" :style="{ background: r.color }" />
            <div class="who">
              <span class="name">{{ r.name }}</span>
              <span class="faint mono facts">
                {{ fmt(r.altitude) }} km · {{ fmt(r.speed, 2) }} km/s · {{ fmt(r.lat, 1) }}°, {{ fmt(r.lon, 1) }}°
              </span>
            </div>
            <button
              v-if="activeView === 'globe'"
              class="btn btn-ghost btn-icon btn-sm"
              :class="{ active: followed === r.index }"
              :aria-label="followed === r.index ? `Stop following ${r.name}` : `Follow ${r.name}`"
              :title="followed === r.index ? 'Stop following' : 'Follow'"
              @click.stop="followed === r.index ? release() : follow(r.index)"
            >
              <Crosshair />
            </button>
          </li>
          <li v-if="listRange.bottom" class="spacer" aria-hidden="true" :style="{ height: `${listRange.bottom}px` }" />
        </ul>
        <p v-if="activeView === 'globe'" class="hint faint">
          Click to select, double-click to follow; click empty space to clear. Esc stops following, C recenters.
        </p>
        <p v-else class="hint faint">The selected spacecraft is the reference; the others are placed relative to it.</p>
      </section>

      <template v-if="activeView !== 'globe'">
        <section>
          <div class="panel-title">Relative to {{ referenceName }}</div>
          <RicReadout v-model:hidden="ricHidden" :rows="relative" compact max-height="300px" />
        </section>
        <section>
          <div class="panel-title">Show</div>
          <label class="toggle">
            <span>Trails</span>
            <button class="switch" role="switch" :aria-checked="options.trails" aria-label="Trails" @click="options.trails = !options.trails" />
          </label>
          <label v-if="activeView === 'space'" class="toggle">
            <span>Labels</span>
            <button class="switch" role="switch" :aria-checked="options.labels" aria-label="Labels" @click="options.labels = !options.labels" />
          </label>
          <label v-if="activeView === 'space'" class="toggle">
            <span>In-track · cross-track grid</span>
            <button class="switch" role="switch" :aria-checked="ricOptions.grid" aria-label="Grid" @click="ricOptions.grid = !ricOptions.grid" />
          </label>
          <label v-if="planeView" class="toggle">
            <span>Same scale on both axes</span>
            <button class="switch" role="switch" :aria-checked="ricOptions.equal" aria-label="Same scale on both axes" @click="ricOptions.equal = !ricOptions.equal" />
          </label>
          <label class="toggle">
            <span>Trail length</span>
            <SelectBox v-model="options.trailSeconds" :options="trailOptions" aria-label="Trail length" />
          </label>
          <p v-if="activeView === 'space'" class="hint faint">Drag to orbit, scroll to zoom, click a spacecraft to make it the reference.</p>
        </section>
      </template>

      <template v-else>
      <section>
        <div class="panel-title">Frame</div>
        <div class="segmented" role="radiogroup" aria-label="Frame">
          <button
            v-for="f in frames"
            :key="f.value"
            role="radio"
            :aria-checked="options.frame === f.value"
            @click="options.frame = f.value"
          >
            {{ f.label }}
          </button>
        </div>
        <p class="hint faint">{{ frameHint }}</p>
      </section>

      <section>
        <div class="panel-title">Earth</div>
        <div class="segmented" role="radiogroup" aria-label="Earth style">
          <button
            v-for="s in styles"
            :key="s.value"
            role="radio"
            :aria-checked="options.style === s.value"
            @click="options.style = s.value"
          >
            {{ s.label }}
          </button>
        </div>
      </section>

      <section>
        <div class="panel-title">Show</div>
        <label v-for="item in toggles" :key="item.key" class="toggle">
          <span>{{ item.label }}</span>
          <button
            class="switch"
            role="switch"
            :aria-checked="options[item.key]"
            :aria-label="item.label"
            @click="options[item.key] = !options[item.key]"
          />
        </label>
        <label class="toggle">
          <span>Axes legend</span>
          <button class="switch" role="switch" :aria-checked="showLegend" aria-label="Axes legend" @click="showLegend = !showLegend" />
        </label>
        <label v-if="multi" class="toggle">
          <span>Relative motion plot</span>
          <button class="switch" role="switch" :aria-checked="showRic" aria-label="Relative motion plot" @click="showRic = !showRic" />
        </label>
        <label class="toggle">
          <span>Trail length</span>
          <SelectBox v-model="options.trailSeconds" :options="trailOptions" aria-label="Trail length" />
        </label>
      </section>
      </template>
      <p class="hint faint credits">
        Globe by CesiumJS; coastlines, borders and imagery from Natural Earth. All served by this console.
      </p>
    </aside>

    <PlansPanel
      v-if="plansOpen && props.id && track"
      class="glass plans-panel"
      :plans="plans"
      :approach="approach"
      :run-id="props.id"
      :can-act="canPredict"
      @close="plansOpen = false"
    />
    <CameraPanel
      v-if="camerasOpen && !plansOpen && track"
      class="camera-panel"
      :class="{ short: debriefOpen }"
      :feeds="cameraFeeds"
      :time="slowT"
      :url-for="cameraUrl"
      @close="camerasOpen = false"
    />
    <DebriefPanel
      v-if="debriefOpen && name && track && hasSamples"
      class="glass debrief-panel"
      :class="{ wide: !panelOpen }"
      :flight="name"
      :time="slowT"
      :playing="playing"
      @seek="seek"
      @close="toggleDebrief"
    />
    <AxesLegend
      v-if="track && hasSamples && showLegend && activeView === 'globe' && !debriefOpen && !plansOpen"
      v-model:hidden="options.hiddenArrows"
      class="legend-panel"
      :class="{ wide: !panelOpen }"
      :arrows="legendArrows"
      :spacecraft="selected === null ? null : track.header.spacecraft[selected]"
      @close="showLegend = false"
    />
    <RicPlot
      v-if="track && hasSamples && multi && showRic && activeView === 'globe' && !debriefOpen && !plansOpen && !camerasOpen"
      v-model:hidden="ricHidden"
      v-model:collapsed="ricCollapsed"
      class="ric-panel"
      :rows="relative"
      :reference="referenceName"
      @expand="(p) => setView('ric2d', p)"
      @scale="onScale"
    />

    <footer v-if="track && hasSamples" class="timeline glass">
      <div class="group view-group" role="group" aria-label="Playback">
        <span
          class="group-label"
          :title="live ? 'Plays back the recorded track on this page; the run keeps flying' : 'Plays back the recorded track'"
        >
          Playback
        </span>
        <button class="btn btn-ghost btn-icon" aria-label="Back to the start" title="Back to the start of the recording" @click="rewind">
          <SkipBack />
        </button>
        <button
          class="btn btn-ghost btn-icon"
          :aria-label="playing || following ? 'Pause the view' : 'Play the view'"
          :title="playTitle"
          @click="togglePlay"
        >
          <component :is="playing || following ? Pause : Play" />
        </button>
        <SelectBox
          v-if="!following"
          v-model="speed"
          class="speed"
          :options="speedOptions"
          aria-label="Replay speed"
          title="Replay speed: simulated seconds per wall second"
        />
        <input
          class="scrubber"
          type="range"
          :min="start"
          :max="end"
          step="any"
          ref="scrubber"
          aria-label="Time shown"
          :title="`The view shows the recorded track: ${resolution}`"
          @input="scrub"
        />
        <span
          class="mono times"
          aria-live="off"
          :title="live ? 'The time shown / the newest recorded step' : 'The time shown / the end of the recording'"
        >
          {{ elapsed }}<span class="faint total"> / {{ formatElapsed(end) }}</span>
        </span>
        <span v-if="waiting" class="faint loading-rows"><LoaderCircle class="spin" />Loading recorded steps…</span>
        <span v-else-if="!live" class="faint resolution" :title="`The view shows the recorded track: ${resolution}`">{{ resolution }}</span>
        <template v-if="live">
          <span v-if="following" class="following" title="The view keeps up with the newest recorded step">
            <Radio />Following live<template v-if="runPaused"> · run paused</template>
          </span>
          <template v-else>
            <span v-if="behind >= 1" class="mono faint behind">{{ formatDuration(behind) }} behind live</span>
            <button class="btn btn-sm live" title="Follow the newest recorded step" @click="goLive"><Radio />Back to live</button>
          </template>
        </template>
      </div>
    </footer>
  </div>
</template>

<style scoped>
.globe {
  position: relative;
  height: 100%;
  overflow: hidden;
  background: #000;
  color: #e7eaf2;
}
.viewport {
  position: absolute;
  inset: 0;
}
.views {
  flex: none;
  width: auto;
}
.views button {
  flex: none;
  padding: 0 12px;
  white-space: nowrap;
}
.panel.wide {
  width: 380px;
}
.stage {
  top: 68px;
  left: var(--space-3);
  right: calc(380px + 2 * var(--space-3));
  bottom: 76px;
  display: flex;
  flex-direction: column;
  padding: var(--space-3) var(--space-4) var(--space-2);
}
.stage.wide {
  right: var(--space-3);
}
.stage-head {
  display: flex;
  justify-content: space-between;
  gap: var(--space-3);
  font-size: 13px;
}
.stage-head strong {
  font-weight: 600;
}
.stage-title {
  display: flex;
  align-items: center;
  gap: var(--space-2);
}
.plane-select {
  width: auto;
}
.stage-head .faint {
  font-size: 12px;
}
.stage-chart {
  flex: 1;
  min-height: 0;
  margin-top: var(--space-2);
}
.tip {
  position: absolute;
  z-index: 5;
  min-width: 160px;
  padding: 8px 10px;
  border-radius: 8px;
  background: rgba(14, 16, 24, 0.95);
  border: 1px solid rgba(255, 255, 255, 0.12);
  box-shadow: 0 8px 24px rgba(0, 0, 0, 0.5);
  font-size: 12px;
  pointer-events: none;
  white-space: nowrap;
}
.tip-who {
  display: flex;
  align-items: center;
  gap: 6px;
  font-weight: 600;
}
.tip-when {
  margin: 2px 0 6px;
  font-size: 11px;
}
.tip dl {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 2px 12px;
  margin: 0;
}
.tip dt {
  color: #9aa3b8;
}
.tip dd {
  margin: 0;
  text-align: right;
  font-family: var(--font-mono);
  font-variant-numeric: tabular-nums;
}
.viewport :deep(.cesium-widget-credits) {
  display: none !important;
}
.glass {
  position: absolute;
  z-index: 2;
  background: rgba(10, 12, 18, 0.78);
  backdrop-filter: blur(10px);
  border: 1px solid rgba(255, 255, 255, 0.08);
  border-radius: var(--radius);
}
.topbar {
  top: var(--space-3);
  left: var(--space-3);
  right: var(--space-3);
  display: flex;
  align-items: center;
  gap: var(--space-3);
  padding: var(--space-1) var(--space-2);
}
.heading {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  min-width: 0;
  flex: 1;
}
h1 {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.clock {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  font-size: 12px;
  line-height: 1.3;
  color: var(--text-muted);
}
.state {
  top: 50%;
  left: 50%;
  transform: translate(-50%, -50%);
  display: flex;
  align-items: center;
  gap: var(--space-2);
  padding: var(--space-3) var(--space-4);
  font-size: 13px;
}
.state svg {
  width: 16px;
  height: 16px;
}
.panel {
  top: 68px;
  right: var(--space-3);
  bottom: 76px;
  width: 300px;
  overflow: auto;
  padding: var(--space-3);
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
}
.panel section {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
}
.count {
  float: right;
  font-weight: 400;
  text-transform: none;
  letter-spacing: 0;
}
.search {
  position: relative;
  display: flex;
  align-items: center;
}
.search > svg {
  position: absolute;
  left: 9px;
  width: 14px;
  height: 14px;
  color: #9aa3b8;
  pointer-events: none;
}
.search input {
  width: 100%;
  height: 30px;
  padding: 0 28px 0 30px;
  border-radius: var(--radius-sm);
  border: 1px solid rgba(255, 255, 255, 0.1);
  background: rgba(255, 255, 255, 0.04);
  color: inherit;
  font: inherit;
  font-size: 12.5px;
}
.search input::-webkit-search-cancel-button {
  display: none;
}
.search input:focus {
  outline: none;
  border-color: var(--accent);
  box-shadow: var(--focus);
}
.search .clear {
  position: absolute;
  right: 4px;
  display: grid;
  place-items: center;
  width: 22px;
  height: 22px;
  border: none;
  border-radius: 4px;
  background: none;
  color: #9aa3b8;
  cursor: pointer;
}
.search .clear:hover {
  color: #fff;
  background: rgba(255, 255, 255, 0.08);
}
.search .clear svg {
  width: 13px;
  height: 13px;
}
.craft {
  list-style: none;
  margin: 0;
  padding: 2px;
  display: flex;
  flex-direction: column;
  gap: 2px;
  max-height: 248px;
  overflow-y: auto;
  overscroll-behavior: contain;
  border: 1px solid rgba(255, 255, 255, 0.06);
  border-radius: var(--radius-sm);
  scrollbar-width: thin;
  scrollbar-color: rgba(255, 255, 255, 0.18) transparent;
}
.craft li.spacer {
  flex: none;
  padding: 0;
  pointer-events: none;
}
.craft li.none {
  cursor: default;
  font-size: 12px;
}
.craft li.none:hover {
  background: none;
}
.craft li {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  padding: 6px var(--space-2);
  border-radius: var(--radius-sm);
  cursor: pointer;
  user-select: none;
}
.craft li:hover {
  background: rgba(255, 255, 255, 0.05);
}
.craft li.on {
  background: rgba(124, 140, 255, 0.16);
}
.craft li:focus-visible {
  outline: none;
  box-shadow: var(--focus);
}
.swatch {
  width: 10px;
  height: 10px;
  border-radius: 50%;
  flex: none;
  box-shadow: 0 0 0 2px rgba(0, 0, 0, 0.6);
}
.who {
  display: flex;
  flex-direction: column;
  min-width: 0;
  flex: 1;
}
.name {
  font-weight: 600;
  font-size: 13px;
}
.facts {
  font-size: 11px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.btn.active {
  color: var(--accent-strong);
  background: var(--accent-soft);
}
.hint {
  margin: 0;
  font-size: 11.5px;
  line-height: 1.45;
}
.credits {
  margin-top: auto;
}
.segmented {
  display: flex;
  padding: 2px;
  gap: 2px;
  border-radius: var(--radius-sm);
  background: rgba(255, 255, 255, 0.05);
}
.segmented button {
  flex: 1;
  height: 28px;
  border: none;
  border-radius: 5px;
  background: none;
  color: #9aa3b8;
  font: inherit;
  font-size: 12.5px;
  cursor: pointer;
}
.segmented button[aria-checked='true'] {
  background: rgba(124, 140, 255, 0.22);
  color: #fff;
  font-weight: 500;
}
.segmented button:focus-visible {
  outline: none;
  box-shadow: var(--focus);
}
.toggle {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-3);
  font-size: 12.5px;
}
.compact {
  height: 28px;
  padding-top: 0;
  padding-bottom: 0;
  font-size: 12px;
  width: auto;
}
.legend-panel {
  position: absolute;
  z-index: 2;
  right: calc(300px + 2 * var(--space-3));
  bottom: 76px;
}
.legend-panel.wide {
  right: var(--space-3);
}
.flag {
  padding: 0 6px;
  border-radius: 999px;
  font-size: 10.5px;
  color: var(--warning);
  background: var(--warning-soft);
}
.flag.danger {
  color: var(--danger);
  background: var(--danger-soft);
}
.plans-panel {
  top: 68px;
  left: var(--space-3);
  bottom: 76px;
  width: min(340px, calc(100% - 2 * var(--space-3)));
}
.camera-panel {
  position: absolute;
  z-index: 2;
  top: 68px;
  left: var(--space-3);
  width: min(300px, calc(100% - 2 * var(--space-3)));
  max-height: calc(100% - 152px);
}
.camera-panel.short {
  max-height: calc(100% - 152px - min(46vh, 460px) - var(--space-3));
}
.debrief-panel {
  left: var(--space-3);
  right: calc(300px + 2 * var(--space-3));
  bottom: 76px;
  height: min(46vh, 460px);
}
.debrief-panel.wide {
  right: var(--space-3);
}
.ric-panel {
  position: absolute;
  z-index: 2;
  left: var(--space-3);
  bottom: 76px;
  width: min(470px, calc(100% - 2 * var(--space-3)));
  max-height: calc(100% - 152px);
  overflow-y: auto;
}
.timeline {
  left: var(--space-3);
  right: var(--space-3);
  bottom: var(--space-3);
  display: flex;
  align-items: center;
  gap: var(--space-2);
  padding: var(--space-1) var(--space-2);
}
.speed {
  width: 76px;
}
.scrubber {
  flex: 1;
  min-width: 60px;
  accent-color: var(--accent);
}
.times {
  font-size: 12px;
  white-space: nowrap;
}
.resolution,
.loading-rows {
  font-size: 11px;
  white-space: nowrap;
}
.loading-rows {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}
.loading-rows svg {
  width: 13px;
  height: 13px;
}
.group {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  min-width: 0;
}
.view-group {
  flex: 1;
}
.group-label {
  padding: 0 var(--space-2) 0 var(--space-1);
  border-right: 1px solid var(--border);
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.06em;
  text-transform: uppercase;
  color: var(--text-muted);
  cursor: help;
}
.following {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 0 var(--space-2);
  font-size: 12px;
  white-space: nowrap;
  color: var(--success);
}
.following svg,
.live svg {
  width: 14px;
  height: 14px;
}
.behind {
  font-size: 11.5px;
  white-space: nowrap;
}
.live {
  gap: 6px;
}
@media (max-width: 760px) {
  .clock {
    display: none;
  }
  .heading h1 {
    display: none;
  }
  .views button {
    padding: 0 8px;
  }
  .stage {
    right: var(--space-3);
  }
  .legend-panel {
    right: var(--space-3);
  }
  .panel.wide {
    width: auto;
  }
  .panel {
    top: auto;
    left: var(--space-3);
    right: var(--space-3);
    bottom: 64px;
    width: auto;
    max-height: 55%;
  }
  .ric-panel {
    display: none;
  }
  .total {
    display: none;
  }
}
</style>
