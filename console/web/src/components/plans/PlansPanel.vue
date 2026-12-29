<script setup lang="ts">
// The Plans panel beside the Visualize views: a run's predictions, the plan being written, and
// a plan set beside its coast (`docs/forward-prediction.md`).
import { LoaderCircle, Rocket, Trash2, Undo2, X } from 'lucide-vue-next'
import { computed, ref } from 'vue'
import Modal from '@/components/ui/Modal.vue'
import SelectBox from '@/components/ui/SelectBox.vue'
import ApproachPlot from './ApproachPlot.vue'
import ApproachStatus from './ApproachStatus.vue'
import RouteEditor from './RouteEditor.vue'
import RouteResult from './RouteResult.vue'
import SpreadPlot from './SpreadPlot.vue'
import { COPIES, FRAMES, HORIZONS, MAX_MANEUVERS, METHODS, STARTS, type Predictions } from '@/composables/usePredictions'
import { flownLine, keptOut, knowledgeLine, scattered, when } from '@/globe/prediction'
import { firedLine, navigationLines } from '@/globe/route'
import { formatElapsed } from '@/globe/time'
import type { ApproachWatch } from '@/composables/useApproach'

const props = defineProps<{
  plans: Predictions
  /** The live run's standing, holds and abort. */
  approach: ApproachWatch
  runId: string
  /** Spacecraft names, for a maneuver's vehicle. */
  craft: string[]
  /** Whether the viewer may predict and plan now: an instructor on a flying run. */
  canPredict: boolean
  /** Whether the viewer may delete predictions. */
  canDelete: boolean
}>()
defineEmits<{ close: [] }>()

const {
  predictions,
  shown,
  stepping,
  choices,
  choice,
  lines,
  coastOfPlan,
  comparison,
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
  route,
  startRoute,
  replan,
} = props.plans
/** The goals a flown route has behind it, at a hold or once it takes no more burns; else null. */
const stoppedAt = computed(() => {
  const flight = shown.value?.flight
  if (!shown.value?.route || !flight || (flight.state === 'flying' && !props.approach.open.value)) return null
  const t = props.approach.now.value ?? Infinity
  return shown.value.summary?.route?.goals.filter((g) => g.arrive_t <= t).length ?? 0
})
/** The goals of the plan to be flown that the ground's navigation is too coarse for. */
const coarse = computed(() => (shown.value?.summary?.route ? navigationLines(shown.value.summary.route) : []))
const canReplan = computed(
  () => props.canPredict && stoppedAt.value !== null && stoppedAt.value < (shown.value?.route?.goals.length ?? 0),
)
const FLIGHT = {
  flying: 'Flying on the live run',
  withdrawn: 'Withdrawn from the live run',
  held: 'Held: no more burns are sent',
  aborted: 'Aborted',
}

function openDraft(): void {
  route.value = null
  startPlan()
}
const confirming = ref(false)
const committing = ref(false)

function confirmCommit(): void {
  committing.value = false
  void commit()
}

/** Metres to one decimal, or kilometres past 10 km. */
function distance(m: number): string {
  return Math.abs(m) >= 10_000 ? `${(m / 1000).toFixed(2)} km` : `${m.toFixed(1)} m`
}
/** Whether the live run is placed in the shown plan's spread. */
const inSpread = computed(() => deviation.value?.spacecraft.some((c) => c.sigmas != null) ?? false)
const craftChoices = () => props.craft.map((n) => ({ value: n, label: n }))

function toggleStepping(): void {
  stepping.value = !stepping.value
}

function cancelDraft(): void {
  draft.value = null
}

function removeManeuver(i: number): void {
  draft.value?.splice(i, 1)
}

function confirmDelete(): void {
  confirming.value = false
  void deleteShown()
}
</script>

<template>
  <aside class="plans" aria-label="Predictions and plans">
    <header>
      <span class="panel-title">Predictions and plans</span>
      <button class="btn btn-ghost btn-icon btn-sm" aria-label="Close the plans panel" title="Close" @click="$emit('close')">
        <X />
      </button>
    </header>

    <ApproachStatus :approach="approach" :can-act="canPredict" />

    <div v-if="canPredict" class="row">
      <SelectBox v-model="horizon" :options="HORIZONS" aria-label="How far ahead to predict" />
      <SelectBox
        v-model="start"
        :options="STARTS"
        aria-label="Where the copy starts"
        title="What the ground knows: the vehicles' sensor readings and the scenario's ground model. Truth: the simulation's state."
      />
      <button class="btn btn-sm" :disabled="busy" title="Snapshot the run now and coast a copy ahead" @click="predictNow">
        <LoaderCircle v-if="busy" class="spin" />
        Predict
      </button>
    </div>
    <p v-else-if="!predictions.length" class="hint faint">
      An instructor can predict a flying run: a copy of it flown ahead from now, without touching the run.
    </p>

    <label v-if="predictions.length" class="toggle">
      <span>Show</span>
      <SelectBox v-model="choice" :options="choices" aria-label="Prediction shown" />
    </label>
    <p v-if="error" class="hint error-text">{{ error }}</p>
    <p v-else-if="shown?.state === 'failed'" class="hint error-text">{{ shown.error || 'The prediction failed.' }}</p>
    <p v-else-if="shown?.state === 'running'" class="hint faint">{{
      shown.route ? 'Working out the burns and flying them in copies…' : 'Flying the copy ahead…'
    }}</p>

    <template v-if="shown?.summary">
      <p class="hint faint">
        <template v-if="shown.plan.length">
          A plan from {{ formatElapsed(shown.summary.from.t) }} to {{ formatElapsed(shown.summary.until) }}<template
            v-if="coastOfPlan"
            >, beside the coast of {{ coastOfPlan.id }}</template
          >.
        </template>
        <template v-else>
          Coasting from {{ formatElapsed(shown.summary.from.t) }} to {{ formatElapsed(shown.summary.until) }}: no
          commands, wheels hold their speed.
        </template>
        <template v-if="shown.summary.start === 'estimate'">
          Started from what the ground knows.
        </template>
        <template v-else>Started from the truth, for analysis.</template>
        {{ stepping ? 'The views show the predicted future; the run flies on.' : 'Dashed on the globe and in RIC 3D.' }}
      </p>
      <ul v-if="shown.summary.start === 'estimate'" class="list" aria-label="What the ground knows">
        <li v-for="(known, name) in shown.summary.ground" :key="name">
          {{ name }}: <span class="faint">{{ knowledgeLine(known) }}</span>
        </li>
      </ul>
      <section v-if="shown.flight" class="flight">
        <div class="panel-title">
          {{ FLIGHT[shown.flight.state] }}
        </div>
        <p class="hint faint">
          Committed at {{ formatElapsed(shown.flight.t) }}; burns at
          {{ shown.flight.burns.map((b) => `${formatElapsed(b.t)} (${b.vehicle})`).join(', ') }}<template
            v-if="shown.flight.state === 'withdrawn'"
            >; {{ shown.flight.withdrawn ?? 0 }} not yet fired were dropped</template
          >.
        </p>
        <ul v-if="shown.flight.fired?.length" class="list">
          <li v-for="b in shown.flight.fired" :key="`${b.maneuver}-${b.t}`" class="mono" :class="{ 'error-text': b.refused }">
            {{ firedLine(b) }}
          </li>
        </ul>
        <table v-if="deviation" class="compare">
          <thead>
            <tr><th>live less plan at {{ formatElapsed(deviation.t) }}</th><th>range</th><th>R</th><th>I</th><th>C</th><th v-if="inSpread">spread</th></tr>
          </thead>
          <tbody>
            <tr v-for="c in deviation.spacecraft" :key="c.spacecraft">
              <th>{{ c.spacecraft }}</th>
              <td class="mono">{{ distance(c.range_m) }}</td>
              <td v-for="(part, k) in c.ric_m" :key="k" class="mono faint">{{ distance(part) }}</td>
              <td v-if="inSpread" :class="{ 'error-text': c.inside === false }" title="Inside: where 99% of the spread's copies are">
                {{ c.inside == null ? '—' : c.inside ? 'inside' : 'outside' }}
              </td>
            </tr>
          </tbody>
        </table>
        <p v-else class="hint faint">The live run is outside the plan's window.</p>
        <button
          v-if="canReplan"
          class="btn btn-sm"
          title="Plan the goals still ahead from where the run is now, so errors so far are taken out"
          @click="replan(stoppedAt ?? 0, approach.now.value ?? shown.summary.from.t)"
        >
          Plan the rest from here
        </button>
        <button v-if="canPredict && shown.flight.state === 'flying'" class="btn btn-sm" :disabled="busy" @click="withdraw">
          <Undo2 />Withdraw burns not yet fired
        </button>
      </section>
      <RouteResult v-if="shown.summary.route || shown.summary.safety" :summary="shown.summary" />
      <ApproachPlot
        v-if="shown.summary.safety"
        :key="shown.id"
        :run-id="runId"
        :prediction="shown"
        :craft="craft"
        :live="approach.safety.value"
      />
      <label class="toggle">
        <span>Step through it</span>
        <button
          class="switch"
          role="switch"
          :aria-checked="stepping"
          aria-label="Step through the prediction"
          @click="toggleStepping"
        />
      </label>
      <table v-if="comparison.length" class="compare">
        <thead>
          <tr><th /><th>plan</th><th>coast</th></tr>
        </thead>
        <tbody>
          <tr v-for="row in comparison" :key="row.what">
            <th>{{ row.what }}</th>
            <td class="mono">{{ row.plan }}</td>
            <td class="mono faint">{{ row.coast }}</td>
          </tr>
        </tbody>
      </table>
      <ul v-if="shown.summary.maneuvers?.length" class="list">
        <li v-for="(m, i) in shown.summary.maneuvers" :key="i" class="mono">{{ flownLine(m) }}</li>
      </ul>
      <ul class="list">
        <li v-if="!lines.length" class="faint">No passes, eclipses or approaches in the window.</li>
        <li v-for="(line, i) in lines" :key="i">
          <span class="mono">{{ when(line.at, 'under way') }}</span>
          {{ line.what }} · <span class="faint">{{ line.who }}</span>
          <span v-if="line.until !== line.at" class="faint mono"> until {{ when(line.until, 'past the window') }}</span>
        </li>
      </ul>
    </template>

    <section v-if="shown?.summary?.start === 'estimate' && (canPredict || shown.spread)" class="plan spread">
      <div class="panel-title">Spread</div>
      <template v-if="shown.spread?.state === 'running'">
        <progress :value="shown.spread.done" :max="shown.spread.copies" aria-label="Copies flown" />
        <div class="row">
          <span class="hint faint">{{ shown.spread.done }} of {{ shown.spread.copies }} copies flown</span>
          <button v-if="canPredict" class="btn btn-ghost btn-sm" :disabled="busy" @click="dropSpread"><X />Cancel</button>
        </div>
      </template>
      <template v-else>
        <p v-if="!shown.spread" class="hint faint">
          Fly many copies, each with different errors in what the ground knows, to see how far the live run may miss.
        </p>
        <p v-else-if="shown.spread.state === 'failed'" class="hint error-text">
          {{ shown.spread.error || 'The spread failed.' }}
        </p>
        <template v-else-if="shown.spread.found">
          <ul v-if="shown.spread.found.keep_out.length" class="list">
            <li v-for="k in keptOut(shown.spread.found)" :key="k.line" :class="{ 'error-text': k.entered }">{{ k.line }}</li>
          </ul>
          <table class="compare">
            <thead>
              <tr><th>{{ shown.spread.found.copies }} copies</th><th>5%</th><th>median</th><th>95%</th></tr>
            </thead>
            <tbody>
              <tr v-for="(row, i) in scattered(shown.spread.found)" :key="i">
                <th>{{ row.what }}</th>
                <td class="mono faint">{{ row.low }}</td>
                <td class="mono">{{ row.mid }}</td>
                <td class="mono faint">{{ row.high }}</td>
              </tr>
            </tbody>
          </table>
          <div v-for="p in shown.spread.found.pairs.filter((q) => q.miss_m.p95 > 0.001)" :key="`${p.a}-${p.b}`">
            <div class="hint">{{ p.b }} relative to {{ p.a }}, off the prediction at {{ formatElapsed(p.t) }}</div>
            <SpreadPlot :misses="p.miss_ric_m" :who="`${p.b} relative to ${p.a}`" />
          </div>
        </template>
        <div v-if="canPredict" class="row">
          <SelectBox v-model="copies" :options="COPIES" aria-label="How many copies to fly" />
          <button
            class="btn btn-sm"
            :disabled="busy || !!spreading"
            :title="spreading ? `${spreading.id}'s spread is being flown` : 'Fly the copies beside the run, at low priority'"
            @click="flySpread"
          >
            {{ shown.spread ? 'Fly it again' : 'Fly the spread' }}
          </button>
        </div>
      </template>
    </section>

    <div v-if="canPredict || (shown && canDelete)" class="row">
      <button
        v-if="canPredict && !route && shown?.state !== 'running'"
        class="btn btn-sm"
        title="Say where to be; the burns are worked out"
        @click="startRoute"
      >
        {{ shown?.route ? 'Change this route' : 'Plan a route' }}
      </button>
      <button v-if="canPredict && shown?.summary && !draft" class="btn btn-sm" @click="openDraft">
        {{ shown.plan.length ? 'Change its burns' : 'Plan a maneuver' }}
      </button>
      <button
        v-if="canPredict && canFly"
        class="btn btn-sm btn-primary"
        :disabled="busy"
        title="Command these burns on the live run through its flight software"
        @click="committing = true"
      >
        <Rocket />Fly on the live run
      </button>
      <button
        v-if="shown && canDelete && shown.state !== 'running'"
        class="btn btn-ghost btn-sm"
        :title="`Delete ${shown.id}`"
        @click="confirming = true"
      >
        <Trash2 />Delete {{ shown.id }}
      </button>
    </div>

    <RouteEditor v-if="route" :plans="plans" :craft="craft" />

    <section v-if="draft" class="plan">
      <div class="panel-title">Plan from {{ draftFrom }}'s snapshot</div>
      <div v-for="(m, i) in draft" :key="i" class="maneuver">
        <div class="row">
          <SelectBox v-model="m.spacecraft" :options="craftChoices()" aria-label="Spacecraft" />
          <input v-model="m.at" class="field mono" aria-label="Run time" title="Run time, as T+m:ss or h:mm:ss" />
          <button class="btn btn-ghost btn-icon btn-sm" aria-label="Remove this maneuver" title="Remove" @click="removeManeuver(i)">
            <X />
          </button>
        </div>
        <div class="row">
          <SelectBox v-model="m.method" :options="METHODS" aria-label="How the Δv is flown" />
          <SelectBox v-model="m.frame" :options="FRAMES" aria-label="Frame of the Δv" />
        </div>
        <div class="row dv">
          <label v-for="(axis, j) in m.frame === 'ric' ? ['R', 'I', 'C'] : ['X', 'Y', 'Z']" :key="axis">
            <span class="faint">{{ axis }}</span>
            <input v-model.number="m.dv[j]" class="field mono" type="number" step="0.01" :aria-label="`Δv ${axis} m/s`" />
          </label>
          <span class="faint">m/s</span>
        </div>
      </div>
      <p v-if="draftError" class="hint error-text">{{ draftError }}</p>
      <div class="row">
        <button class="btn btn-sm" :disabled="draft.length >= MAX_MANEUVERS" @click="addManeuver">Add maneuver</button>
        <button class="btn btn-sm btn-primary" :disabled="busy || !draft.length || !!draftError" @click="predictPlan">
          <LoaderCircle v-if="busy" class="spin" />
          Predict plan
        </button>
        <button class="btn btn-ghost btn-sm" @click="cancelDraft">Cancel</button>
      </div>
      <p class="hint faint">
        Each plan is flown in a copy from the same snapshot. Thruster burns use the vehicle's own thrusters and tank, the
        attitude held by an ideal controller; RIC is the vehicle's own frame at the maneuver.
      </p>
    </section>

    <Modal :open="committing" :title="`Fly ${shown?.id ?? ''} on the live run`" @close="committing = false">
      <p>
        At each burn's time the ground arms propulsion and sends <span class="mono">FCS_BURN</span> to the vehicle:
        the plan's Δv along the body axis it points at that moment, at the force its thrusters give along it. The
        flight software flies the burn; contact, limits and attitude decide what it delivers.
      </p>
      <p v-for="line in coarse" :key="line" class="warn">{{ line }}</p>
      <p v-if="shown?.summary?.route?.corrections?.length">
        Legs with corrections have their burns sized when they are due, from what the ground knows then, so they will
        differ from the plan's. Each is held to the approach rules and to a limit on how far it may differ.
      </p>
      <p v-if="shown?.flight == null && shown?.summary?.route?.stages.some((s) => s > 0)">
        Burns after a go/no-go are sent only once you call a go at that hold.
      </p>
      <p v-if="shown?.summary?.route && !shown.summary.route.met" class="error-text">
        This route does not meet every goal in its copy.
      </p>
      <p v-if="shown?.summary?.safety?.violations.length" class="error-text">
        This plan breaks the approach rules in its copy.
      </p>
      <p v-if="flying" class="error-text">{{ flying.id }} is flying; withdraw it first.</p>
      <template #footer>
        <button class="btn" @click="committing = false">Cancel</button>
        <button class="btn btn-primary" :disabled="!!flying" @click="confirmCommit"><Rocket />Fly it</button>
      </template>
    </Modal>

    <Modal :open="confirming" :title="`Delete ${shown?.id ?? ''}`" @close="confirming = false">
      <p>
        Delete {{ shown?.id }}'s snapshot, track and summary<template v-if="deletedWith.length"
          >, and the plans flown from it: {{ deletedWith.join(', ') }}</template
        >? A finished flight's record keeps its copy.
      </p>
      <template #footer>
        <button class="btn" @click="confirming = false">Cancel</button>
        <button class="btn btn-danger" @click="confirmDelete"><Trash2 />Delete</button>
      </template>
    </Modal>
  </aside>
</template>

<style scoped>
.plans {
  overflow: auto;
  padding: var(--space-3);
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
}
header {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.row {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
}
.toggle {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-3);
  font-size: 12.5px;
}
.hint {
  margin: 0;
  font-size: 11.5px;
  line-height: 1.45;
}
.warn {
  color: var(--warning);
}
.error-text {
  color: var(--danger);
}
.list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 4px;
  font-size: 12px;
}
.compare {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}
.compare th,
.compare td {
  text-align: left;
  padding: 2px 4px;
  font-weight: normal;
}
.compare td {
  white-space: nowrap;
}
.compare thead th {
  color: var(--text-faint);
  font-size: 11px;
}
.plan,
.flight {
  display: grid;
  gap: 8px;
}
.flight {
  padding-top: 6px;
  border-top: 1px solid var(--border);
}
.spread {
  padding-top: 6px;
  border-top: 1px solid var(--border);
}
.spread progress {
  width: 100%;
  height: 6px;
  accent-color: var(--accent);
}
.maneuver {
  display: grid;
  gap: 4px;
  padding: 6px 0;
  border-top: 1px solid var(--border);
}
.field {
  min-width: 0;
  flex: 1;
  padding: 3px 6px;
  font-size: 12px;
  background: transparent;
  color: inherit;
  border: 1px solid var(--border);
  border-radius: 4px;
}
.dv label {
  display: flex;
  align-items: center;
  gap: 4px;
  flex: 1;
}
</style>
