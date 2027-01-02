<script setup lang="ts">
import { CircleCheck, Download, Hammer, LoaderCircle, PlaneTakeoff } from 'lucide-vue-next'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { api, ApiError, saveBlob } from '@/api/client'
import type { FirmwareBuild, Prediction, Reservation, RunRecord } from '@/api/types'
import PlanCautions from '@/components/planner/PlanCautions.vue'
import { durationFor } from '@/components/run/launchPlan'
import Modal from '@/components/ui/Modal.vue'
import { formatElapsed } from '@/globe/time'
import { useEditorStore } from '@/stores/editor'
import { useRunsStore } from '@/stores/runs'
import FirmwarePanel from './FirmwarePanel.vue'
import { parseCrew } from '@/components/run/crew'
import PortsTable from '@/components/run/PortsTable.vue'

const props = defineProps<{
  open: boolean
  /** A plan made on this text before launch, to fly from the run's start. */
  plan?: Prediction | null
}>()
const emit = defineEmits<{ close: []; started: [run: RunRecord] }>()

const editor = useEditorStore()
const runs = useRunsStore()

const duration = ref('')
const untilStopped = ref(false)
const PACES = [1, 2, 5, 10] as const
const pace = ref<number | null>(1)
const paceText = ref('1')
const error = ref<string | null>(null)
const busy = ref(false)
const crewText = ref('')

const cosmosTruth = ref(true)
const downloading = ref(false)

/** The flight slots held for this flight; their ports are the ones COSMOS dials. */
const reservation = ref<Reservation | null>(null)
const reserving = ref(false)
/** Renew the hold well inside its 30 minutes while the dialog stays open. */
const RENEW_MS = 5 * 60 * 1000
let renewing = 0
watch(reservation, (held) => {
  window.clearInterval(renewing)
  if (!held) return
  renewing = window.setInterval(async () => {
    try {
      if (reservation.value?.id === held.id) reservation.value = await api.renew(held.id)
    } catch {
      if (reservation.value?.id === held.id) reservation.value = null
    }
  }, RENEW_MS)
})

/** A firmware build started from this dialog, and the text it builds. */
const build = ref<FirmwareBuild | null>(null)
const buildText = ref('')
const buildError = ref<string | null>(null)
let poll = 0

const doc = computed(() => (editor.doc ?? {}) as Record<string, unknown>)
const declared = computed(() => {
  const sim = doc.value.simulation as Record<string, unknown> | undefined
  return typeof sim?.duration === 'number' ? sim.duration : null
})

watch(
  () => props.open,
  (open) => {
    if (!open) {
      releaseSlots()
      return
    }
    error.value = null
    duration.value = String(durationFor(declared.value, planEnd.value))
    untilStopped.value = false
    crewText.value = ''
    cosmosTruth.value = true
    buildError.value = null
    setPace(1)
    void editor.refreshPlan()
  },
)

const durationError = computed(() => {
  if (untilStopped.value) return null
  const n = Number(duration.value)
  return Number.isFinite(n) && n > 0 ? null : 'Enter a positive number of seconds'
})
/** When the plan ends, in run time. */
const planEnd = computed(() => props.plan?.summary?.until ?? null)
const cutShort = computed(() => !untilStopped.value && planEnd.value !== null && Number(duration.value) < planEnd.value)
const blocked = computed(() => editor.errors.length > 0)
const vehicles = computed(() =>
  ((doc.value.spacecraft as Record<string, unknown>[] | undefined) ?? [])
    .map((s) => s.name)
    .filter((n): n is string => typeof n === 'string'),
)
const crew = computed(() => parseCrew(crewText.value, vehicles.value))

function setPace(value: number | null): void {
  pace.value = value
  paceText.value = value === null ? '' : String(value)
}

function onPaceInput(): void {
  const n = Number(paceText.value)
  pace.value = paceText.value.trim() === '' ? null : n
}

const paceError = computed(() =>
  pace.value === null || (Number.isFinite(pace.value) && pace.value > 0 && pace.value <= 1000)
    ? null
    : 'Pace is a rate from above 0 to 1000',
)

/** The build under way or finished for the text in the editor, if any. */
const currentBuild = computed(() => (build.value && buildText.value === editor.text ? build.value : null))
const building = computed(() => currentBuild.value?.state === 'building')
const needsBuild = computed(() => !!editor.plan?.needs_build && !editor.planStale)
const buildBlocked = computed(() => editor.plan?.vehicles.some((v) => v.status === 'blocked') ?? false)
/** Every spacecraft has firmware for this text: the plan says so, or this dialog just built it. */
/** Slots held and firmware built: the plugin can be downloaded and the run can fly. */
const prepared = computed(() => !!reservation.value && firmwareReady.value)

/** Hold slots for the scenario, then build any firmware it lacks. */
async function prepare(): Promise<void> {
  buildError.value = null
  reserving.value = true
  try {
    if (!reservation.value) reservation.value = await api.reserve(editor.text, editor.stem)
  } catch (err) {
    buildError.value = err instanceof Error ? err.message : String(err)
    return
  } finally {
    reserving.value = false
  }
  if (needsBuild.value && !building.value) await startBuild()
}

function releaseSlots(): void {
  window.clearInterval(renewing)
  const held = reservation.value
  reservation.value = null
  if (held) void api.release(held.id).catch(() => undefined)
}

const firmwareReady = computed(
  () =>
    currentBuild.value?.state === 'built' ||
    (!!editor.plan && !editor.plan.needs_build && !editor.planStale && !buildBlocked.value),
)

async function startBuild(): Promise<void> {
  buildError.value = null
  buildText.value = editor.text
  try {
    build.value = await api.startBuild(editor.text, editor.stem)
    follow()
  } catch (err) {
    buildError.value = err instanceof Error ? err.message : String(err)
  }
}

function follow(): void {
  window.clearTimeout(poll)
  if (!build.value || build.value.state !== 'building') return
  const id = build.value.id
  poll = window.setTimeout(async () => {
    try {
      const next = await api.build(id)
      if (build.value?.id !== id) return
      build.value = next
      if (next.state === 'built') void editor.refreshPlan()
      if (next.state === 'failed') buildError.value = next.error ?? 'the build failed'
      follow()
    } catch (err) {
      buildError.value = err instanceof Error ? err.message : String(err)
    }
  }, 1000)
}
onBeforeUnmount(() => {
  window.clearTimeout(poll)
  releaseSlots()
})

async function downloadPlugin(): Promise<void> {
  downloading.value = true
  error.value = null
  try {
    const blob = await api.cosmosPlugin(editor.text, editor.stem, cosmosTruth.value, reservation.value?.base ?? 0)
    saveBlob(blob, `${editor.stem}-cosmos.zip`)
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  } finally {
    downloading.value = false
  }
}

const wallEstimate = computed(() => {
  if (untilStopped.value || durationError.value) return null
  if (pace.value === null) return 'as fast as the host allows'
  if (paceError.value) return null
  const seconds = Number(duration.value) / pace.value
  return `about ${seconds < 90 ? `${Math.round(seconds)} s` : `${Math.round(seconds / 60)} min`} of flight`
})

async function launch(): Promise<void> {
  if (durationError.value || paceError.value || crew.value.error || blocked.value || !reservation.value) return
  busy.value = true
  error.value = null
  try {
    if (editor.dirty) {
      const saved = await editor.save()
      if (!saved) {
        error.value = 'The file changed on disk since you opened it: resolve that before flying.'
        return
      }
    }
    const record = await api.startRun({
      scenario_id: editor.id!,
      etag: editor.etag,
      duration: untilStopped.value ? undefined : Number(duration.value),
      run_until_stopped: untilStopped.value,
      pace: pace.value,
      crew: crew.value.crew,
      reservation: reservation.value.id,
      plan: props.plan?.id,
    })
    reservation.value = null
    runs.upsert(record)
    emit('started', record)
  } catch (err) {
    error.value = err instanceof ApiError || err instanceof Error ? err.message : String(err)
    if (err instanceof ApiError && /prepare again/.test(err.message)) reservation.value = null
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <Modal :open="open" :title="plan ? `Fly ${editor.stem} with ${plan.id}` : 'Fly scenario'" width="600px" @close="emit('close')">
    <div class="form">
      <div v-if="blocked" class="notice error">
        The scenario has {{ editor.errors.length }} error{{ editor.errors.length > 1 ? 's' : '' }}: fix them first.
      </div>

      <div v-if="plan" class="cautions">
        <p>
          The run is held at its start while {{ plan.id }}'s burns are worked out from where the spacecraft are, then
          they are sent and the clock runs on. If they turn out worse than planned, nothing is sent and you decide.
        </p>
        <PlanCautions :plan="plan" />
      </div>

      <div class="row">
        <div class="col" :class="{ off: untilStopped }">
          <label class="label" for="run-duration">Duration</label>
          <div class="with-unit">
            <input
              id="run-duration"
              :value="untilStopped ? '' : duration"
              class="input mono"
              :class="{ invalid: durationError }"
              :disabled="untilStopped"
              :placeholder="untilStopped ? 'no end' : ''"
              inputmode="decimal"
              @input="duration = ($event.target as HTMLInputElement).value"
            />
            <span class="unit">s sim</span>
          </div>
          <p class="hint faint">
            <template v-if="untilStopped">The run flies until someone stops it.</template>
            <span v-else-if="cutShort" class="short">{{ plan!.id }} runs to {{ formatElapsed(planEnd!) }}, after this run ends.</span>
            <template v-else>
              {{ declared !== null ? `The scenario declares ${declared} s.` : 'The scenario declares no duration.' }}
            </template>
          </p>
        </div>
        <label class="toggle">
          <button class="switch" role="switch" :aria-checked="untilStopped" @click="untilStopped = !untilStopped" />
          Run until stopped
        </label>
      </div>

      <div>
        <span class="label">Pace</span>
        <div class="pace">
          <button
            v-for="p in PACES"
            :key="p"
            type="button"
            class="chip"
            :class="{ on: pace === p }"
            :aria-pressed="pace === p"
            @click="setPace(p)"
          >
            {{ p }}×
          </button>
          <button type="button" class="chip" :class="{ on: pace === null }" :aria-pressed="pace === null" @click="setPace(null)">
            Max
          </button>
          <div class="with-unit custom">
            <input
              v-model="paceText"
              class="input mono"
              :class="{ invalid: paceError }"
              inputmode="decimal"
              placeholder="max"
              aria-label="Pace, simulated seconds per wall second"
              @input="onPaceInput"
            />
            <span class="unit">×</span>
          </div>
        </div>
        <p class="hint faint">
          <template v-if="paceError">{{ paceError }}.</template>
          <template v-else>
            Simulated seconds per wall second<template v-if="wallEstimate">: {{ wallEstimate }}</template>.
            A rate the host cannot keep up with runs flat out; the world log reports the pace achieved.
          </template>
        </p>
      </div>

      <div>
        <label class="label" for="run-crew">Crew</label>
        <input
          id="run-crew"
          v-model="crewText"
          class="input mono"
          :class="{ invalid: crew.error }"
          placeholder="trainee   or   ada:chief bob:deputy"
        />
        <p class="hint faint">
          <template v-if="crew.error">{{ crew.error }}.</template>
          <template v-else>
            Who flies this run, by sign-in name; <code>name:{{ vehicles[0] ?? 'chief' }}</code> limits them to one
            spacecraft. Crew see their run's objectives, status and result, without truth.
          </template>
        </p>
      </div>

      <section class="step">
        <h3><span class="num">1</span>Prepare the flight</h3>
        <p class="hint faint">
          Sets aside the ground ports this flight uses, and builds any flight software the scenario lacks. A
          scenario gets the ports it had last time when they are free.
        </p>
        <FirmwarePanel
          :plan="editor.plan"
          :loading="editor.planning"
          :error="editor.planError"
          :stale="editor.planStale"
          :progress="currentBuild?.vehicles ?? null"
          compact
          @refresh="editor.refreshPlan()"
        />
        <div class="step-action">
          <p v-if="prepared" class="done">
            <CircleCheck />Ready. The ports below are held for this flight while this dialog is open.
          </p>
          <template v-else-if="building">
            <p class="faint"><LoaderCircle class="spin" />Building: a first build takes a few minutes.</p>
          </template>
          <template v-else>
            <button
              class="btn btn-primary"
              :disabled="reserving || buildBlocked || blocked || !editor.plan || editor.planStale"
              @click="prepare"
            >
              <LoaderCircle v-if="reserving" class="spin" /><Hammer v-else />Prepare
            </button>
            <p v-if="buildBlocked" class="faint">A spacecraft is blocked: fix the scenario first.</p>
          </template>
          <p v-if="buildError" class="notice error">{{ buildError }}</p>
        </div>
      </section>

      <section class="step" :class="{ waiting: !prepared }">
        <h3><span class="num">2</span>Install the COSMOS plugin</h3>
        <PortsTable v-if="reservation" :rows="reservation.vehicles" :truth="cosmosTruth" hide-slot />
        <p class="hint faint">
          The zip holds the plugin, the CFDP setup and a README with the install steps and the ports COSMOS dials.
          Set the plugin's <code>link_host</code> and <code>truth_host</code> to where your COSMOS reaches the link
          service and truth gateway when you install it. Skip this
          step to fly without COSMOS.
        </p>
        <div class="step-action">
          <button class="btn" :disabled="!prepared || downloading" @click="downloadPlugin">
            <LoaderCircle v-if="downloading" class="spin" /><Download v-else />Download COSMOS plugin
          </button>
          <label class="toggle plain">
            <button
              class="switch"
              role="switch"
              :aria-checked="cosmosTruth"
              :disabled="!prepared"
              @click="cosmosTruth = !cosmosTruth"
            />
            Include truth targets
          </label>
        </div>
        <p class="hint faint">
          COSMOS shows every target to everyone who uses it: leave truth out when trainees must not see
          <code>TRUTH_</code> telemetry.
        </p>
      </section>

      <p v-if="error" class="notice error">{{ error }}</p>
    </div>
    <template #footer>
      <span v-if="!prepared" class="faint save-note">Prepare the flight first.</span>
      <span v-else-if="editor.dirty" class="faint save-note">Unsaved changes are saved first.</span>
      <button class="btn" @click="emit('close')">Cancel</button>
      <button
        class="btn btn-primary"
        :disabled="busy || !!durationError || !!paceError || !!crew.error || blocked || !prepared"
        @click="launch"
      >
        <PlaneTakeoff />{{ editor.dirty ? 'Save and fly' : 'Fly' }}
      </button>
    </template>
  </Modal>
</template>

<style scoped>
.cautions {
  display: grid;
  gap: var(--space-2);
  font-size: 13px;
}
.cautions > :deep(p) {
  margin: 0;
}
.short {
  color: var(--warning);
}
.col.off .label,
.col.off .unit {
  color: var(--text-faint);
}
.col.off .input {
  opacity: 0.5;
  cursor: not-allowed;
}
.form {
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
}
.row {
  display: flex;
  gap: var(--space-4);
  align-items: flex-start;
}
.col {
  flex: 1;
  min-width: 0;
}
.col.narrow {
  flex: 0 0 190px;
}
.with-unit {
  position: relative;
}
.unit {
  position: absolute;
  right: 10px;
  top: 7px;
  font-size: 12px;
  color: var(--text-faint);
}
.pace {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-2);
  align-items: center;
}
.chip {
  height: 32px;
  min-width: 48px;
  padding: 0 var(--space-3);
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-sm);
  background: var(--surface);
  color: var(--text-muted);
  font: inherit;
  font-weight: 500;
  cursor: pointer;
}
.chip.on {
  border-color: var(--accent);
  background: var(--accent-soft);
  color: var(--accent-strong);
}
.custom {
  width: 96px;
}
.toggle {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  margin-top: 26px;
  white-space: nowrap;
}
.hint {
  margin: 4px 0 0;
  font-size: 12px;
}
.toggle.plain {
  margin-top: 0;
  margin-left: var(--space-2);
}
.step {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  padding-top: var(--space-3);
  border-top: 1px solid var(--border);
}
.step h3 {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  margin: 0;
  font-size: 13.5px;
  font-weight: 600;
}
.num {
  display: grid;
  place-items: center;
  width: 20px;
  height: 20px;
  border-radius: 50%;
  background: var(--accent-soft, rgba(124, 140, 255, 0.18));
  color: var(--accent);
  font-size: 11.5px;
}
.step.waiting > :not(h3) {
  opacity: 0.55;
}
.step-action {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2);
}
.step-action p {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin: 0;
  font-size: 12.5px;
}
.step-action svg {
  width: 15px;
  height: 15px;
}
.done {
  color: var(--success);
}
.inline {
  width: 13px;
  height: 13px;
  vertical-align: -2px;
  margin-right: 4px;
}
.notice {
  margin: 0;
  padding: var(--space-2) var(--space-3);
  border-radius: var(--radius-sm);
  font-size: 13px;
}
.notice.warn {
  background: var(--warning-soft);
  color: var(--warning);
}
.notice.error {
  background: var(--danger-soft);
  color: var(--danger);
}
.save-note {
  margin-right: auto;
  align-self: center;
  font-size: 12px;
}
</style>
