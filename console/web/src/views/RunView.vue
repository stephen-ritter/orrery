<script setup lang="ts">
import { session } from '@/auth/session'
import { ArrowLeft, CircleAlert, Download, FileCode2, FolderOpen, LoaderCircle, Orbit, Route, Square, Trash2 } from 'lucide-vue-next'
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { RouterLink, useRouter } from 'vue-router'
import { api, saveBlob } from '@/api/client'
import type { FirmwarePlan, Frame, LogLine, RunComponents, RunRecord, RunTimeline } from '@/api/types'
import FirmwarePanel from '@/components/editor/FirmwarePanel.vue'
import CameraGrid, { type CameraTile } from '@/components/run/CameraGrid.vue'
import FrameViewer from '@/components/run/FrameViewer.vue'
import LogView from '@/components/run/LogView.vue'
import PhaseStepper from '@/components/run/PhaseStepper.vue'
import LaunchPlan from '@/components/run/LaunchPlan.vue'
import LinkModes from '@/components/run/LinkModes.vue'
import CommandPanel from '@/components/run/CommandPanel.vue'
import EventTimeline from '@/components/run/EventTimeline.vue'
import InstructorPanel from '@/components/run/InstructorPanel.vue'
import GradePanel from '@/components/run/GradePanel.vue'
import CrewPanel from '@/components/run/CrewPanel.vue'
import DeviceTracePanel from '@/components/run/DeviceTracePanel.vue'
import PortsTable from '@/components/run/PortsTable.vue'
import { flightName } from '@/components/run/grade'
import {
  currentPace,
  estimateSimSeconds,
  formatDuration,
  formatTime,
  paceLabel,
  secondsBetween,
  statusLabel,
  statusTone,
} from '@/components/run/status'
import TimeControls from '@/components/run/TimeControls.vue'
import Modal from '@/components/ui/Modal.vue'
import { useEventStream } from '@/composables/useEventStream'
import { isActive, useRunsStore } from '@/stores/runs'
import { useToasts } from '@/stores/toasts'

const props = defineProps<{ id: string }>()
const router = useRouter()
const runs = useRunsStore()
const toasts = useToasts()

const run = ref<RunRecord | null>(null)
const lines = shallowRef<LogLine[]>([])
const counts = ref<Record<string, { count: number; latest: string }>>({})
const error = ref<string | null>(null)
const now = ref(Date.now())
const stopping = ref(false)
const confirmDelete = ref(false)
const viewer = ref<{ camera: string; frames: Frame[] } | null>(null)
const snapshot = ref<string | null>(null)
const timeline = ref<RunTimeline>({ events: [], scheduled: [] })
const components = ref<RunComponents | null>(null)
let clock: number | undefined
let timelineTimer: number | undefined
let seq = 0

// The timeline is polled while the run flies and read when it ends.
const TIMELINE_POLL_MS = 2000
async function refreshTimeline(): Promise<void> {
  try {
    timeline.value = await api.timeline(props.id)
  } catch {
    /* a run that never flew has no timeline */
  }
}
async function loadComponents(): Promise<void> {
  try {
    components.value = await api.components(props.id)
  } catch {
    components.value = null
  }
}

// A replayed log arrives line by line; lines join the view once per animation frame.
const MAX_LINES = 20000
let pending: LogLine[] = []
let flushing = 0
function flushLines(): void {
  flushing = 0
  const next = lines.value.concat(pending)
  pending = []
  lines.value = next.length > MAX_LINES ? next.slice(-MAX_LINES * 0.75) : next
}
function clearLines(): void {
  window.cancelAnimationFrame(flushing)
  flushing = 0
  pending = []
  lines.value = []
}

const streamUrl = computed(() => `/api/runs/${encodeURIComponent(props.id)}/events`)
useEventStream(streamUrl, {
  status: (data) => {
    run.value = data as RunRecord
    runs.upsert(run.value)
  },
  log: (data) => {
    const { source, line } = data as { source: string; line: string }
    pending.push({ seq: ++seq, source, line })
    if (!flushing) flushing = window.requestAnimationFrame(flushLines)
  },
  frame: (data) => {
    const { camera, count, latest } = data as { camera: string; count: number; latest: string }
    counts.value = { ...counts.value, [camera]: { count, latest } }
    if (viewer.value?.camera === camera) scheduleViewer()
  },
})

async function load(): Promise<void> {
  try {
    run.value = await api.run(props.id)
    const index = await api.runFrames(props.id, 1)
    const next: Record<string, { count: number; latest: string }> = {}
    for (const [cam, data] of Object.entries(index.cameras)) {
      const latest = data.frames.at(-1)
      if (latest) next[cam] = { count: data.count, latest: latest.name }
    }
    counts.value = next
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  }
}

onMounted(() => {
  void load()
  void refreshTimeline()
  void loadComponents()
  clock = window.setInterval(() => (now.value = Date.now()), 1000)
  timelineTimer = window.setInterval(() => {
    if (run.value && isActive(run.value.status)) void refreshTimeline()
  }, TIMELINE_POLL_MS)
})
onBeforeUnmount(() => {
  window.clearInterval(clock)
  window.clearInterval(timelineTimer)
  window.clearTimeout(viewerTimer)
  clearLines()
})
watch(
  () => props.id,
  () => {
    clearLines()
    counts.value = {}
    timeline.value = { events: [], scheduled: [] }
    components.value = null
    void load()
    void refreshTimeline()
    void loadComponents()
  },
)
watch(
  () => run.value?.status,
  (status, before) => {
    if (status && before && status !== before) void refreshTimeline()
  },
)

const active = computed(() => (run.value ? isActive(run.value.status) : false))
const downloading = ref(false)
const downloadError = ref<string | null>(null)

async function download(): Promise<void> {
  if (!run.value) return
  downloading.value = true
  downloadError.value = null
  try {
    saveBlob(await api.runArchive(run.value.id), `${run.value.stem}-${run.value.id}.zip`)
  } catch (err) {
    downloadError.value = `Download failed: ${err instanceof Error ? err.message : String(err)}`
  } finally {
    downloading.value = false
  }
}
const fetchingPlugin = ref(false)
const pluginTruth = ref(true)
async function downloadPlugin(): Promise<void> {
  if (!run.value) return
  fetchingPlugin.value = true
  try {
    saveBlob(await api.runCosmosPlugin(run.value.id, pluginTruth.value), `${run.value.stem}-cosmos.zip`)
  } catch (err) {
    toasts.error(err, 'The COSMOS plugin could not be made')
  } finally {
    fetchingPlugin.value = false
  }
}
const hasDevices = computed(() => Object.values(run.value?.devices ?? {}).some((names) => names.length > 0))
const flight = computed(() => flightName(run.value?.flight_dir))

/** The launch-time firmware plan, or one built from live build states for runs started without one. */
const firmware = computed<FirmwarePlan | null>(() => {
  const r = run.value
  if (!r) return null
  if (r.firmware) return r.firmware
  const builds = Object.keys(r.builds ?? {})
  if (!builds.length) return null
  return {
    vehicles: builds.map((vehicle) => ({
      vehicle,
      status: 'current',
      apps: [],
      predicted: null,
      stamped: null,
      reasons: [],
      apps_added: [],
      apps_removed: [],
    })),
    cfs_pin: null,
    core_fetched: true,
    needs_build: false,
    notes: [],
  }
})
const elapsed = computed(() => {
  void now.value
  return run.value ? secondsBetween(run.value.created, run.value.finished) : null
})
const flightProgress = computed(() => {
  const r = run.value
  if (!r?.options.duration) return null
  const flown = estimateSimSeconds(r, now.value)
  if (flown === null) return null
  const seconds = Math.min(r.options.duration, flown)
  return { seconds, fraction: seconds / r.options.duration }
})
const pace = computed(() => (run.value ? currentPace(run.value) : null))
const paused = computed(() => active.value && run.value?.clock?.paused === true)

function updated(next: RunRecord): void {
  run.value = next
  runs.upsert(next)
}

const cameraTiles = computed<CameraTile[]>(() => {
  const declared = (run.value?.cameras ?? []).map((c) => ({
    id: String(c.camera_id ?? 1),
    label: `camera ${c.camera_id ?? 1} · ${c.parent ?? '?'}`,
  }))
  const seen = new Set(declared.map((c) => c.id))
  for (const id of Object.keys(counts.value)) if (!seen.has(id)) declared.push({ id, label: `camera ${id}` })
  return declared.map((c) => ({
    ...c,
    count: counts.value[c.id]?.count ?? 0,
    latest: counts.value[c.id]?.latest ?? null,
  }))
})

const frameUrl = (name: string) => api.runFrameUrl(props.id, name)

async function openCamera(camera: string): Promise<void> {
  viewer.value = { camera, frames: [] }
  await refreshViewer()
}

// A live camera's full frame list is refetched at most every VIEWER_REFRESH_MS.
const VIEWER_REFRESH_MS = 2000
let viewerTimer: number | undefined
function scheduleViewer(): void {
  if (viewerTimer === undefined) {
    viewerTimer = window.setTimeout(() => {
      viewerTimer = undefined
      void refreshViewer()
    }, VIEWER_REFRESH_MS)
  }
}

let refreshing = false
async function refreshViewer(): Promise<void> {
  if (!viewer.value || refreshing) return
  refreshing = true
  try {
    const index = await api.runFrames(props.id)
    if (viewer.value) viewer.value = { ...viewer.value, frames: index.cameras[viewer.value.camera]?.frames ?? [] }
  } finally {
    refreshing = false
  }
}

async function stop(): Promise<void> {
  stopping.value = true
  try {
    run.value = await api.stopRun(props.id)
    toasts.info('Stopping: the world ends at its next tick and the flight record is kept')
  } catch (err) {
    toasts.error(err, 'Stop failed')
  } finally {
    stopping.value = false
  }
}

async function remove(): Promise<void> {
  try {
    await api.deleteRun(props.id)
    confirmDelete.value = false
    await router.push('/runs')
  } catch (err) {
    toasts.error(err, 'Delete failed')
  }
}

async function showSnapshot(): Promise<void> {
  snapshot.value = (await api.runScenario(props.id)).text
}
</script>

<template>
  <div class="page run">
    <div v-if="error" class="empty"><CircleAlert />{{ error }}</div>
    <div v-else-if="!run" class="empty"><LoaderCircle class="spin" />Loading…</div>
    <template v-else>
      <header class="page-header">
        <div class="heading">
          <RouterLink to="/runs" class="btn btn-ghost btn-icon" aria-label="All runs"><ArrowLeft /></RouterLink>
          <div>
            <div class="title-row">
              <h1 class="mono">{{ run.stem }}</h1>
              <span class="badge" :class="statusTone(run.status)">
                <span v-if="active && !paused" class="dot pulse" />{{ statusLabel(run.status) }}
              </span>
              <span v-if="paused" class="badge badge-warning">paused at tick {{ run.clock?.tick }}</span>
            </div>
            <p>
              {{ run.title ?? 'Untitled' }} · started {{ formatTime(run.created) }} ·
              {{ formatDuration(elapsed) }} elapsed ·
              {{ pace === null ? 'unpaced' : `${paceLabel(pace)} pace` }}
            </p>
          </div>
        </div>
        <div class="actions">
          <RouterLink :to="`/runs/${encodeURIComponent(run.id)}/visualize`" class="btn btn-primary"><Orbit />Visualize</RouterLink>
          <RouterLink :to="`/runs/${encodeURIComponent(run.id)}/plan`" class="btn"><Route />Plan</RouterLink>
          <button class="btn" @click="showSnapshot"><FileCode2 />Flown scenario</button>
          <button
            v-if="!active && session.can('instructor')"
            class="btn"
            :disabled="downloading"
            title="The run's files, frames and flight record as one zip"
            @click="download"
          >
            <component :is="downloading ? LoaderCircle : Download" :class="{ spin: downloading }" />Download
          </button>
          <RouterLink v-if="session.can('author')" :to="`/scenarios/${run.scenario_id}`" class="btn">Open in editor</RouterLink>
          <span v-if="downloadError" class="faint" role="alert">{{ downloadError }}</span>
          <TimeControls v-if="active && session.can('instructor')" :run="run" @updated="updated" />
          <button v-if="active && session.can('instructor')" class="btn btn-danger" :disabled="stopping || run.status === 'finishing'" @click="stop">
            <Square />Stop
          </button>
          <button v-else-if="!active && session.can('instructor')" class="btn btn-ghost btn-icon" aria-label="Delete run" title="Delete run" @click="confirmDelete = true">
            <Trash2 />
          </button>
        </div>
      </header>

      <section class="card progress">
        <PhaseStepper :run="run" :now="now" />
        <div v-if="flightProgress" class="flight">
          <div class="bar"><div class="fill" :style="{ width: `${flightProgress.fraction * 100}%` }" /></div>
          <span class="faint mono">
            ≈ {{ formatDuration(flightProgress.seconds) }} of {{ formatDuration(run.options.duration) }} simulated
          </span>
        </div>
        <div v-else-if="run.options.duration === null && run.phases.flying" class="faint">
          Runs until stopped.
        </div>
        <div v-else-if="pace === null && run.phases.flying" class="faint">
          Unpaced: the world log reports the pace achieved when the flight ends.
        </div>
        <LaunchPlan :run="run" />
        <LinkModes v-if="run.status === 'flying' && session.can('instructor')" :run="run" />
        <InstructorPanel
          v-if="run.status === 'flying' && session.can('instructor')"
          :run="run"
          :components="components"
          :events="timeline.events"
          @applied="refreshTimeline"
        />
        <CommandPanel v-if="run.status === 'flying' && session.can('instructor')" :run="run" @applied="refreshTimeline" />
        <CrewPanel v-if="session.can('instructor')" :run="run" @updated="updated" />
        <EventTimeline
          v-if="run.phases.flying || timeline.events.length"
          :timeline="timeline"
          :duration="run.options.duration"
          :cancel-in="run.status === 'flying' && session.can('instructor') ? run.id : undefined"
          @changed="refreshTimeline"
        />
        <p v-if="run.error" class="run-error"><CircleAlert />{{ run.error }}</p>
        <div v-if="!active" class="result">
          <span v-if="run.flight?.run_status" class="badge" :class="run.flight.run_status === 'ok' ? 'badge-success' : 'badge-danger'">
            run status {{ run.flight.run_status }}
          </span>
          <span v-if="run.flight?.healthy !== undefined && run.flight?.healthy !== null" class="badge" :class="run.flight.healthy ? 'badge-success' : 'badge-warning'">
            lockstep {{ run.flight.healthy ? 'healthy' : 'unhealthy' }}
          </span>
          <span v-if="run.exit_code !== null" class="badge mono">exit {{ run.exit_code }}</span>
          <span v-if="run.flight_dir" class="faint mono dir" :title="run.flight_dir"><FolderOpen />{{ run.flight_dir }}</span>
        </div>
        <GradePanel v-if="!active && flight && session.can('instructor')" :flight="flight" />
      </section>

      <div class="columns">
        <section class="cameras">
          <div class="panel-title">Cameras</div>
          <CameraGrid
            v-if="cameraTiles.length"
            :cameras="cameraTiles"
            :url-for="frameUrl"
            :live="active"
            @open="openCamera"
          />
          <p v-else class="faint">This scenario has no <code>[[camera]]</code>, so scryer is not started.</p>
          <div v-if="run.ports?.length" class="fw">
            <div class="panel-title">Ground ports</div>
            <PortsTable :rows="run.ports" truth />
            <div v-if="active && session.can('observer')" class="plugin">
              <button
                class="btn"
                :disabled="fetchingPlugin"
                title="The COSMOS plugins for this run, on the ports above"
                @click="downloadPlugin"
              >
                <component :is="fetchingPlugin ? LoaderCircle : Download" :class="{ spin: fetchingPlugin }" />COSMOS plugin
              </button>
              <label class="faint"><input v-model="pluginTruth" type="checkbox" /> with truth targets</label>
            </div>
          </div>
          <div v-if="firmware" class="fw">
            <FirmwarePanel :plan="firmware" :builds="run.builds" compact launched />
          </div>
        </section>
        <LogView :lines="lines" :vehicles="run.vehicles" class="logs" />
      </div>

      <section v-if="hasDevices && run.phases.flying" class="card devices">
        <DeviceTracePanel kind="run" :source="run.id" :live="active" />
      </section>

      <FrameViewer
        v-if="viewer"
        :title="cameraTiles.find((c) => c.id === viewer!.camera)?.label ?? `camera ${viewer.camera}`"
        :frames="viewer.frames"
        :url-for="frameUrl"
        :live="active"
        @close="viewer = null"
      />

      <Modal :open="snapshot !== null" title="Scenario as flown" width="760px" @close="snapshot = null">
        <pre class="snapshot">{{ snapshot }}</pre>
      </Modal>
      <Modal :open="confirmDelete" title="Delete run" @close="confirmDelete = false">
        <p>Delete this run's record, log and rendered frames? Its flight record is kept.</p>
        <template #footer>
          <button class="btn" @click="confirmDelete = false">Cancel</button>
          <button class="btn btn-danger" @click="remove"><Trash2 />Delete</button>
        </template>
      </Modal>
    </template>
  </div>
</template>

<style scoped>
.devices {
  margin-top: var(--space-4);
}
.run {
  display: flex;
  flex-direction: column;
}
.heading {
  display: flex;
  align-items: flex-start;
  gap: var(--space-2);
}
.title-row {
  display: flex;
  align-items: center;
  gap: var(--space-3);
}
.actions {
  display: flex;
  gap: var(--space-2);
}
.progress {
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
  padding: var(--space-4) var(--space-5);
  margin-bottom: var(--space-4);
}
.flight {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  font-size: 12px;
}
.bar {
  flex: 1;
  height: 6px;
  border-radius: 6px;
  background: var(--surface-2);
  overflow: hidden;
}
.fill {
  height: 100%;
  background: linear-gradient(90deg, var(--accent), var(--teal));
  transition: width 1s linear;
}
.run-error {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  margin: 0;
  color: var(--danger);
}
.run-error svg {
  width: 16px;
  height: 16px;
}
.result {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-2);
}
.dir {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.dir svg {
  width: 14px;
  height: 14px;
}
.columns {
  flex: 1;
  min-height: 420px;
  display: grid;
  grid-template-columns: minmax(280px, 1fr) minmax(0, 1.4fr);
  gap: var(--space-4);
}
.cameras {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
  min-width: 0;
}
.plugin {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  margin-top: var(--space-2);
  font-size: 12px;
}
.fw {
  margin-top: var(--space-3);
}
.logs {
  min-height: 420px;
  max-height: calc(100vh - 300px);
}
.snapshot {
  margin: 0;
  max-height: 65vh;
  overflow: auto;
  font-family: var(--font-mono);
  font-size: 12.5px;
  white-space: pre;
}
@media (max-width: 1100px) {
  .columns {
    grid-template-columns: 1fr;
  }
}
</style>
