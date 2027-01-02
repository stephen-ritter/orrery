<script setup lang="ts">
// The planner of a run (`docs/forward-prediction.md`): predict it, plan routes and burns, see
// what they do, and fly one while the live run is drawn over it. Before launch it plans from a
// scenario's start, and a run of that scenario then finds the routes.
import { ArrowLeft, CircleAlert, CircleCheck, CircleX, LoaderCircle, Orbit, Pencil, PlaneTakeoff, Rocket, Route, Trash2, TriangleAlert } from 'lucide-vue-next'
import { computed, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { api } from '@/api/client'
import type { Draft, Prediction, RunRecord } from '@/api/types'
import { session } from '@/auth/session'
import RunDialog from '@/components/editor/RunDialog.vue'
import ApproachView from '@/components/planner/ApproachView.vue'
import ArrivalCosts from '@/components/planner/ArrivalCosts.vue'
import FlightStatus from '@/components/planner/FlightStatus.vue'
import FlyDialog from '@/components/planner/FlyDialog.vue'
import ManeuverEditor from '@/components/planner/ManeuverEditor.vue'
import PlanDetails from '@/components/planner/PlanDetails.vue'
import PlanList from '@/components/planner/PlanList.vue'
import PlanTimeline from '@/components/planner/PlanTimeline.vue'
import RouteEditor from '@/components/planner/RouteEditor.vue'
import StageTabs from '@/components/planner/StageTabs.vue'
import SpreadView from '@/components/planner/SpreadView.vue'
import TimeChart from '@/components/planner/TimeChart.vue'
import ApproachStatus from '@/components/plans/ApproachStatus.vue'
import LaunchPlan from '@/components/run/LaunchPlan.vue'
import RunChip from '@/components/run/RunChip.vue'
import Modal from '@/components/ui/Modal.vue'
import SelectBox from '@/components/ui/SelectBox.vue'
import { useApproach } from '@/composables/useApproach'
import { HORIZONS, STARTS, usePredictions } from '@/composables/usePredictions'
import { useRelativePaths } from '@/composables/useRelativePaths'
import { closingSeries, draftPlaces, goalPlaces, limitSteps, pairsOf, rangeSeries, verdicts, type RelPoint, type Tone } from '@/globe/planner'
import { metres } from '@/globe/prediction'
import { formatElapsed } from '@/globe/time'
import { useTrack, type TrackSource } from '@/globe/useTrack'
import { useEditorStore } from '@/stores/editor'
import { isActive, useRunsStore } from '@/stores/runs'

const props = defineProps<{
  /** A run, or a draft with `beforeLaunch`. */
  id: string
  beforeLaunch?: boolean
}>()
const url = useRoute()
const router = useRouter()

const runs = useRunsStore()
const run = computed(() => runs.runs.find((r) => r.id === props.id) ?? null)
watch(
  () => props.id,
  (id) => {
    if (!props.beforeLaunch && !run.value) void api.run(id).then(runs.upsert, () => undefined)
  },
  { immediate: true },
)
const activeRun = computed(() => (run.value && isActive(run.value.status) ? run.value : null))
const flying = computed(() => activeRun.value?.status === 'flying')
/** The scenario planned before launch. */
const scenario = ref<Draft | null>(null)
const openError = ref<string | null>(null)
watch(
  () => props.id,
  async (id) => {
    if (!props.beforeLaunch) return
    scenario.value = null
    openError.value = null
    try {
      scenario.value = await api.draft(id)
    } catch (err) {
      openError.value = err instanceof Error ? err.message : String(err)
    }
  },
  { immediate: true },
)
const canPredict = computed(() => (props.beforeLaunch ? !!scenario.value : flying.value) && session.can('instructor'))

const source = computed<TrackSource | null>(() => (props.beforeLaunch ? null : { kind: 'run', id: props.id }))
const { track, error: trackError, revision } = useTrack(source)
const craft = computed(() => scenario.value?.vehicles ?? track.value?.header.spacecraft ?? [])
/** The rules between spacecraft, and where they are: live, or at the scenario's start. */
const standing = computed(() => approach.safety.value?.pairs ?? scenario.value?.pairs)
/** The run time flown so far. */
const now = computed(() => {
  void revision.value
  return track.value?.span?.[1] ?? null
})

const plans = usePredictions(
  () => props.id,
  () => craft.value,
  // The vehicle with approach rules is the one that moves.
  () => Math.max(craft.value.indexOf(standing.value?.[0]?.spacecraft ?? ''), 0),
)
const { predictions, shown, choice, busy, error, horizon, start, route, draft, canFly } = plans
const approach = useApproach(
  () => props.id,
  () => flying.value,
  () => plans.flying.value,
  plans.refresh,
)

// Control makes and flies the plan a run was launched with.
watch(
  () => `${activeRun.value?.plan?.id} ${activeRun.value?.plan?.state}`,
  () => void plans.refresh(),
)

// The plan shown is kept in the address; with none named, the one flying or the newest opens.
if (typeof url.query.plan === 'string') choice.value = url.query.plan
let opened = false
watch(predictions, (all) => {
  if (opened || !all.length) return
  opened = true
  if (!all.some((p) => p.id === choice.value)) choice.value = (plans.flying.value ?? all[all.length - 1]).id
})
watch(choice, (id) => {
  if (id && id !== url.query.plan) void router.replace({ query: { ...url.query, plan: id } })
})

const pairs = computed(() => pairsOf(shown.value, craft.value, standing.value, route.value))
const pairIndex = ref(0)
watch(
  () => shown.value?.id,
  () => (pairIndex.value = 0),
)
const pair = computed(() => pairs.value[pairIndex.value] ?? null)
const pairChoices = computed(() => pairs.value.map((p, value) => ({ value, label: `${p.spacecraft} about ${p.around}` })))

const { planned, flown, radius, loading } = useRelativePaths(
  () => props.id,
  () => shown.value,
  () => craft.value,
  () => pair.value,
  () => now.value,
)
const summary = computed(() => shown.value?.summary ?? null)
const at = ref<number | null>(null)
const live = computed<RelPoint | null>(() => {
  const p = standing.value?.find((q) => q.spacecraft === pair.value?.spacecraft && q.around === pair.value?.around)
  if (p) return { t: approach.safety.value?.t ?? 0, r: p.ric_m[0], i: p.ric_m[1], c: p.ric_m[2] }
  return flying.value ? (flown.value[flown.value.length - 1] ?? null) : null
})
const burns = computed(() => (summary.value?.maneuvers ?? []).filter((m) => m.spacecraft === pair.value?.spacecraft).map((m) => m.t))
const goals = computed(() => (route.value ? [] : goalPlaces(shown.value, pair.value)))
const drafted = computed(() => draftPlaces(route.value, pair.value))
const range = computed(() => rangeSeries(planned.value))
const flownRange = computed(() => rangeSeries(flown.value))
const closing = computed(() => closingSeries(planned.value))
const flownClosing = computed(() => closingSeries(flown.value))
const limit = computed(() => limitSteps(pair.value, planned.value))
const headlines = computed(() => (summary.value ? verdicts(summary.value) : []))
const ICONS: Record<Tone, unknown> = { good: CircleCheck, warn: TriangleAlert, bad: CircleX, plain: null }

type Stage = 'path' | 'costs' | 'spread'
const stage = ref<Stage>('path')
const stages = computed(() => [
  { value: 'path' as const, label: 'Path' },
  ...(summary.value?.route?.options.some((o) => o.length > 2) ? [{ value: 'costs' as const, label: 'Arrival times' }] : []),
  { value: 'spread' as const, label: 'Spread' },
])
/** The view shown: a plan without the one chosen shows its path. */
const onStage = computed<Stage>(() => (stages.value.some((s) => s.value === stage.value) ? stage.value : 'path'))

const editing = computed(() => !!route.value || !!draft.value)
/** The goals a flown route has behind it, at a hold or once it takes no more burns; else null. */
const stoppedAt = computed(() => {
  const flight = shown.value?.flight
  if (!shown.value?.route || !flight || (flight.state === 'flying' && !approach.open.value)) return null
  const t = now.value ?? Infinity
  return summary.value?.route?.goals.filter((g) => g.arrive_t <= t).length ?? 0
})
const canReplan = computed(() => canPredict.value && stoppedAt.value !== null && stoppedAt.value < (shown.value?.route?.goals.length ?? 0))

/** Start a route from the run now, whatever is shown. */
function planFromNow(): void {
  choice.value = ''
  plans.startRoute(now.value ?? 0)
  stage.value = 'path'
}
/** Finished routes planned on this scenario before launch. */
const earlier = ref<Prediction[]>([])
watch(
  () => (props.beforeLaunch ? null : props.id),
  async (id) => {
    earlier.value = []
    if (!id) return
    try {
      const { predictions: made } = await api.runDraft(id)
      earlier.value = made.filter((p) => p.route && p.state === 'done').reverse()
    } catch {
      /* a run without them plans as usual */
    }
  },
  { immediate: true },
)
function adopt(p: Prediction): void {
  if (!p.route) return
  choice.value = ''
  plans.adopt(p.route, now.value ?? 0)
  stage.value = 'path'
}
function editBurns(): void {
  route.value = null
  plans.startPlan()
}
const committing = ref(false)
function fly(): void {
  committing.value = false
  void plans.commit()
}
const editor = useEditorStore()
const launching = ref(false)
const opening = ref(false)
/** Open the Fly dialog on the scenario with the plan shown, if the file is the one planned on. */
async function launch(): Promise<void> {
  const planned = scenario.value
  if (!planned) return
  opening.value = true
  error.value = null
  try {
    await editor.load(planned.scenario_id)
    if (editor.loadError) error.value = editor.loadError
    else if (editor.text !== planned.text)
      error.value = 'The scenario file differs from the one planned on here. Open it, and plan on it as it is now.'
    else launching.value = true
  } finally {
    opening.value = false
  }
}
function onStarted(started: RunRecord): void {
  launching.value = false
  void router.push(`/runs/${started.id}`)
}
const confirming = ref(false)
function remove(): void {
  confirming.value = false
  void plans.deleteShown().then(() => (choice.value = predictions.value[predictions.value.length - 1]?.id ?? ''))
}
const mps = (v: number) => !v ? '0 m/s' : `${v.toFixed(Math.abs(v) < 0.1 && v ? 3 : 2)} m/s`
const span = (v: number) => (v ? metres(v) : '0 m')
const km = (v: number) => `${v.toFixed(1)} km`
</script>

<template>
  <div class="planner">
    <header>
      <RouterLink
        :to="beforeLaunch ? `/scenarios/${scenario?.scenario_id ?? ''}` : `/runs/${encodeURIComponent(id)}`"
        class="btn btn-ghost btn-icon"
        :aria-label="beforeLaunch ? 'Back to the scenario' : 'Back to the run'"
        ><ArrowLeft
      /></RouterLink>
      <h1>Plan <span class="mono">{{ scenario?.stem ?? track?.header.scenario ?? run?.stem ?? id }}</span></h1>
      <span v-if="beforeLaunch" class="badge badge-accent" title="From the scenario's start; nothing is flying">before launch</span>
      <RunChip v-if="activeRun" :run="activeRun" :can-control="session.can('instructor')" @updated="runs.upsert" />
      <span v-else-if="run" class="badge">not flying</span>
      <span v-if="now !== null" class="clock mono">{{ formatElapsed(now) }}</span>
      <RouterLink
        v-if="!beforeLaunch"
        :to="{ path: `/runs/${encodeURIComponent(id)}/visualize`, query: shown ? { plan: shown.id } : {} }"
        class="btn btn-sm to3d"
      >
        <Orbit />Visualize
      </RouterLink>
    </header>

    <aside class="left card" aria-label="Plans">
      <template v-if="canPredict">
        <button class="btn btn-primary" :disabled="!!route" title="Say where to be; the burns are worked out" @click="planFromNow">
          <Route />Plan a route
        </button>
        <button class="btn" :disabled="busy" :title="beforeLaunch ? 'Coast a copy from the scenario\'s start' : 'Snapshot the run now and coast a copy ahead'" @click="plans.predictNow">
          <LoaderCircle v-if="busy" class="spin" />Predict a coast
        </button>
        <label class="field">
          <span>Look ahead</span>
          <SelectBox v-model="horizon" :options="HORIZONS" aria-label="How far ahead to predict" />
        </label>
        <label class="field" title="What the ground knows: the vehicles' sensor readings and the scenario's ground model. Truth: the simulation's state.">
          <span>Start from</span>
          <SelectBox v-model="start" :options="STARTS" aria-label="Where the copy starts" />
        </label>
      </template>
      <p v-else-if="!beforeLaunch" class="faint small">
        {{ flying ? 'An instructor plans this run.' : 'Planning needs a flying run. What was planned stays here.' }}
      </p>
      <div v-if="earlier.length && canPredict" class="earlier">
        <span class="panel-title">From before launch</span>
        <button
          v-for="p in earlier"
          :key="p.id"
          class="btn btn-sm"
          :disabled="!!route"
          title="Open this route, to work its burns out from where the run is now"
          @click="adopt(p)"
        >
          {{ p.id }}: {{ p.route!.goals.length }} goal{{ p.route!.goals.length > 1 ? 's' : '' }}
        </button>
      </div>
      <p v-if="beforeLaunch && predictions.length" class="faint small">
        Choose a plan to launch a run that flies it. Any run of this scenario also offers the routes on its Plan page.
      </p>
      <PlanList v-if="predictions.length" v-model="choice" :predictions="predictions" class="list" />
    </aside>

    <main>
      <LaunchPlan v-if="activeRun?.plan && activeRun.plan.state !== 'flying'" :run="activeRun" />
      <p v-if="error || trackError || openError" class="problem" role="alert"><CircleAlert />{{ error ?? trackError ?? openError }}</p>
      <div v-if="headlines.length" class="verdicts">
        <div v-for="v in headlines" :key="v.label" class="card verdict" :class="v.tone" :title="`${v.label}: ${v.value}, ${v.note}`">
          <span class="what"><component :is="ICONS[v.tone]" v-if="ICONS[v.tone]" />{{ v.label }}</span>
          <strong>{{ v.value }}</strong>
          <span class="faint">{{ v.note }}</span>
        </div>
      </div>

      <section class="card stage" aria-label="What it does">
        <StageTabs v-if="summary && (onStage !== 'path' || !pair)" v-model="stage" :stages="stages" class="alone" />
        <div class="stage-body">
          <template v-if="onStage === 'path'">
            <ApproachView
              v-if="pair && (summary || drafted.length)"
              v-model:at="at"
              :pair="pair"
              :planned="planned"
              :flown="flown"
              :goals="goals"
              :draft="drafted"
              :burns="burns"
              :live="live"
              :live-name="beforeLaunch ? 'at the start' : 'now'"
            >
              <StageTabs v-if="summary" v-model="stage" :stages="stages" />
              <SelectBox v-if="pairs.length > 1" v-model="pairIndex" :options="pairChoices" aria-label="Motion shown" class="pair" />
              <LoaderCircle v-if="loading" class="spin" />
            </ApproachView>
            <TimeChart
              v-else-if="summary && radius.length"
              v-model:at="at"
              title="Distance from the centre of the planet"
              :series="radius"
              :from="summary.from.t"
              :until="summary.until"
              :format="km"
              :burns="(summary.maneuvers ?? []).map((m) => m.t)"
              :now="now"
              :zero="false"
              axis
            />
          </template>
          <ArrivalCosts v-else-if="onStage === 'costs' && summary?.route" :route="summary.route" />
          <SpreadView v-else-if="onStage === 'spread'" :plans="plans" :can-predict="canPredict" />
          <div v-if="shown?.state === 'running'" class="cover">
            <LoaderCircle class="spin" />{{ shown.route ? 'Working out the burns and flying them in copies…' : 'Flying the copy ahead…' }}
          </div>
          <div v-else-if="shown?.state === 'failed'" class="cover bad"><CircleAlert />{{ shown.error || 'The prediction failed.' }}</div>
          <div v-else-if="!summary && !route" class="cover">
            {{ canPredict ? 'Plan a route: say where to be, and the burns are worked out on copies.' : 'Nothing has been planned on this run.' }}
          </div>
        </div>
      </section>

      <section v-if="summary" class="card clocked" aria-label="Over time">
        <template v-if="pair && planned.length">
          <TimeChart
            v-model:at="at"
            class="chart"
            :title="`Range to ${pair.around}`"
            :series="range"
            :flown="flownRange"
            :from="summary.from.t"
            :until="summary.until"
            :format="span"
            :burns="burns"
            :now="now"
          />
          <TimeChart
            v-model:at="at"
            class="chart axis"
            title="Closing speed"
            :series="closing"
            :flown="flownClosing"
            :limit="limit"
            limit-name="limit"
            :from="summary.from.t"
            :until="summary.until"
            :format="mps"
            :burns="burns"
            :now="now"
            axis
          />
        </template>
        <PlanTimeline v-model:at="at" :summary="summary" :now="now" />
      </section>
    </main>

    <aside class="right card" aria-label="Plan">
      <ApproachStatus :approach="approach" :can-act="canPredict" />
      <RouteEditor v-if="route" :plans="plans" :craft="craft" :before-launch="beforeLaunch" />
      <ManeuverEditor v-else-if="draft" :plans="plans" :craft="craft" />
      <template v-if="shown && !editing">
        <div class="actions">
          <button v-if="canPredict && canFly && !beforeLaunch" class="btn btn-primary" :disabled="busy" title="Command these burns on the live run through its flight software" @click="committing = true">
            <Rocket />Fly on the live run
          </button>
          <button v-if="canPredict && canFly && beforeLaunch" class="btn btn-primary" :disabled="opening" title="Launch a run of this scenario that flies these burns" @click="launch">
            <LoaderCircle v-if="opening" class="spin" /><PlaneTakeoff v-else />Fly with this plan
          </button>
          <button v-if="canPredict && (summary || (shown.route && shown.state === 'failed'))" class="btn btn-sm" @click="plans.startRoute(now ?? 0)"><Pencil />{{ shown.route ? 'Change this route' : 'Plan a route from here' }}</button>
          <button v-if="canPredict && summary" class="btn btn-sm" @click="editBurns">{{ shown.plan.length ? 'Change its burns' : 'Plan burns by hand' }}</button>
          <button v-if="session.can('instructor') && shown.state !== 'running'" class="btn btn-ghost btn-sm" :title="`Delete ${shown.id}`" @click="confirming = true">
            <Trash2 />Delete
          </button>
        </div>
        <FlightStatus :plans="plans" :can-act="canPredict">
          <button
            v-if="canReplan && summary"
            class="btn btn-sm"
            title="Plan the goals still ahead from where the run is now, so errors so far are taken out"
            @click="plans.replan(stoppedAt ?? 0, now ?? summary.from.t)"
          >
            Plan the rest from here
          </button>
        </FlightStatus>
        <PlanDetails v-if="summary" :plans="plans" />
      </template>
      <p v-else-if="!editing" class="faint small">Choose a plan to see its goals and burns.</p>
    </aside>

    <RunDialog v-if="beforeLaunch" :open="launching" :plan="shown" @close="launching = false" @started="onStarted" />
    <FlyDialog :open="committing" :plan="shown" :flying="plans.flying.value" @close="committing = false" @fly="fly" />
    <Modal :open="confirming" :title="`Delete ${shown?.id ?? ''}`" @close="confirming = false">
      <p>
        Delete {{ shown?.id }}'s snapshot, track and summary<template v-if="plans.deletedWith.value.length"
          >, and the plans flown from it: {{ plans.deletedWith.value.join(', ') }}</template
        >? A finished flight's record keeps its copy.
      </p>
      <template #footer>
        <button class="btn" @click="confirming = false">Cancel</button>
        <button class="btn btn-danger" @click="remove"><Trash2 />Delete</button>
      </template>
    </Modal>
  </div>
</template>

<style scoped>
.planner {
  display: grid;
  grid-template: auto minmax(0, 1fr) / 220px minmax(0, 1fr) 380px;
  gap: 12px;
  width: 100%;
  min-width: 0;
  height: 100%;
  padding: 12px 16px 16px;
}
header {
  display: flex;
  grid-column: 1 / -1;
  align-items: center;
  gap: 12px;
}
h1 {
  font-size: 18px;
}
.clock {
  color: var(--text-muted);
}
.to3d {
  margin-left: auto;
}
.left,
.right {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-height: 0;
  padding: 12px;
  overflow: auto;
}
.right {
  gap: 18px;
  padding: 16px;
}
.list {
  margin-top: 6px;
  padding-top: 10px;
  border-top: 1px solid var(--border);
}
.field {
  display: grid;
  gap: 4px;
  font-size: 12px;
  color: var(--text-muted);
}
.earlier {
  display: grid;
  gap: 6px;
}
.small {
  margin: 0;
  font-size: 12.5px;
}
main {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
  min-height: 0;
  overflow: auto;
  container-type: inline-size;
}
.problem {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0;
  color: var(--danger);
}
.verdicts {
  display: grid;
  grid-auto-columns: minmax(0, 1fr);
  grid-auto-flow: column;
  gap: 8px;
}
.verdict {
  display: grid;
  gap: 1px;
  align-content: start;
  padding: 7px 10px;
  font-size: 11.5px;
}
.verdict > * {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.verdict strong {
  font-size: 17px;
  font-weight: 600;
  line-height: 1.3;
}
.what {
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--text-muted);
}
.what svg {
  flex: none;
  width: 14px;
  height: 14px;
}
.good .what svg {
  color: var(--success);
}
.warn .what svg {
  color: var(--warning);
}
.bad .what svg {
  color: var(--danger);
}
.stage {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 10px;
  min-height: 320px;
  padding: 10px 12px 12px;
}
.alone {
  align-self: flex-start;
}
.pair {
  width: auto;
}
.stage-body {
  position: relative;
  flex: 1;
  min-height: 0;
}
.cover {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  padding: 24px;
  color: var(--text-muted);
  text-align: center;
  background: color-mix(in srgb, var(--surface) 82%, transparent);
}
.cover.bad {
  color: var(--danger);
}
.clocked {
  flex: none;
  display: grid;
  gap: 4px;
  padding: 10px 12px;
}
.chart {
  height: 88px;
}
.chart.axis {
  height: 106px;
}
.actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.actions .btn-primary {
  flex: 1 0 100%;
}
@container (max-width: 760px) {
  .verdicts {
    grid-template-columns: repeat(3, minmax(0, 1fr));
    grid-auto-flow: row;
  }
}
@container (max-width: 480px) {
  .verdicts {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
@media (max-width: 1440px) {
  .planner {
    grid-template-columns: 200px minmax(0, 1fr) 330px;
  }
}
@media (max-width: 1180px) {
  .planner {
    grid-template: auto max-content max-content / 200px minmax(0, 1fr);
    overflow: auto;
  }
  main,
  .left,
  .right {
    min-height: max-content;
    overflow: visible;
  }
  .right {
    grid-column: 1 / -1;
  }
}
@media (max-width: 760px) {
  .planner {
    display: flex;
    flex-direction: column;
    width: 100%;
    min-width: 0;
    overflow: hidden auto;
  }
  .planner > * {
    flex: none;
    width: 100%;
  }
  header {
    flex-wrap: wrap;
  }
  main {
    overflow: visible;
  }
  .stage {
    min-height: 460px;
  }
}
</style>
