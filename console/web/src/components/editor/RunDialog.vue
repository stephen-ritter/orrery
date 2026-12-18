<script setup lang="ts">
import { PlaneTakeoff } from 'lucide-vue-next'
import { computed, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { api, ApiError } from '@/api/client'
import type { RunRecord } from '@/api/types'
import Modal from '@/components/ui/Modal.vue'
import { useEditorStore } from '@/stores/editor'
import { useRunsStore } from '@/stores/runs'
import FirmwarePanel from './FirmwarePanel.vue'
import { parseCrew } from '@/components/run/crew'

const props = defineProps<{ open: boolean }>()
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

const doc = computed(() => (editor.doc ?? {}) as Record<string, unknown>)
const declared = computed(() => {
  const sim = doc.value.simulation as Record<string, unknown> | undefined
  return typeof sim?.duration === 'number' ? sim.duration : null
})

watch(
  () => props.open,
  (open) => {
    if (!open) return
    error.value = null
    duration.value = declared.value !== null ? String(declared.value) : '600'
    untilStopped.value = false
    crewText.value = ''
    cosmosTruth.value = true
    setPace(1)
    void editor.refreshPlan()
  },
)

const durationError = computed(() => {
  if (untilStopped.value) return null
  const n = Number(duration.value)
  return Number.isFinite(n) && n > 0 ? null : 'Enter a positive number of seconds'
})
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

const wallEstimate = computed(() => {
  if (untilStopped.value || durationError.value) return null
  if (pace.value === null) return 'as fast as the host allows'
  if (paceError.value) return null
  const seconds = Number(duration.value) / pace.value
  return `about ${seconds < 90 ? `${Math.round(seconds)} s` : `${Math.round(seconds / 60)} min`} of flight`
})

async function launch(): Promise<void> {
  if (durationError.value || paceError.value || crew.value.error || blocked.value) return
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
      cosmos_truth: cosmosTruth.value,
    })
    runs.upsert(record)
    emit('started', record)
  } catch (err) {
    error.value = err instanceof ApiError || err instanceof Error ? err.message : String(err)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <Modal :open="open" title="Fly scenario" width="600px" @close="emit('close')">
    <div class="form">
      <div v-if="runs.active" class="notice warn">
        One scenario flies at a time, and
        <RouterLink :to="`/runs/${runs.active.id}`">{{ runs.active.stem }}</RouterLink> is {{ runs.active.status }}.
      </div>
      <div v-if="blocked" class="notice error">
        The scenario has {{ editor.errors.length }} error{{ editor.errors.length > 1 ? 's' : '' }}: fix them first.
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

      <label class="toggle plain">
        <button class="switch" role="switch" :aria-checked="cosmosTruth" @click="cosmosTruth = !cosmosTruth" />
        Install truth targets in COSMOS
      </label>
      <p class="hint faint truth-hint">
        COSMOS shows every installed target to everyone who uses it. Turn this off when trainees fly from COSMOS and
        must not see <code>TRUTH_</code> telemetry.
      </p>

      <FirmwarePanel
        :plan="editor.plan"
        :loading="editor.planning"
        :error="editor.planError"
        :stale="editor.planStale"
        compact
      />

      <p v-if="error" class="notice error">{{ error }}</p>
    </div>
    <template #footer>
      <span v-if="editor.dirty" class="faint save-note">Unsaved changes are saved first.</span>
      <button class="btn" @click="emit('close')">Cancel</button>
      <button
        class="btn btn-primary"
        :disabled="busy || !!durationError || !!paceError || !!crew.error || blocked || !!runs.active"
        @click="launch"
      >
        <PlaneTakeoff />{{ editor.dirty ? 'Save and fly' : 'Fly' }}
      </button>
    </template>
  </Modal>
</template>

<style scoped>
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
}
.truth-hint {
  margin-top: calc(-1 * var(--space-3));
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
