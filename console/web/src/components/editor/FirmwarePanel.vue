<script setup lang="ts">
import { CircleCheck, Clock, Cpu, Hammer, LoaderCircle, OctagonX, RefreshCw } from 'lucide-vue-next'
import { computed } from 'vue'
import type { BuildState, FirmwarePlan, VehiclePlan } from '@/api/types'

const props = defineProps<{
  plan: FirmwarePlan | null
  loading?: boolean
  error?: string | null
  compact?: boolean
  launched?: boolean
  stale?: boolean
  /** A launched run's build state per spacecraft, while and after it builds. */
  builds?: Record<string, BuildState> | null
  /** A build started ahead of a run: each spacecraft's state and progress from 0 to 1. */
  progress?: Record<string, { state: BuildState; progress: number }> | null
}>()
const emit = defineEmits<{ refresh: [] }>()

type Meta = Record<VehiclePlan['status'], { label: string; tone: string; icon: unknown }>

const ahead: Meta = {
  current: { label: 'built', tone: 'success', icon: CircleCheck },
  rebuild: { label: 'rebuilds', tone: 'warning', icon: Hammer },
  build: { label: 'first build', tone: 'warning', icon: Hammer },
  blocked: { label: 'blocked', tone: 'danger', icon: OctagonX },
}

/** A launched run's plan records what happened before boot, so it reads in the past tense. */
const done: Meta = {
  current: { label: 'already built', tone: 'success', icon: CircleCheck },
  rebuild: { label: 'rebuilt', tone: 'success', icon: Hammer },
  build: { label: 'built', tone: 'success', icon: Hammer },
  blocked: { label: 'blocked', tone: 'danger', icon: OctagonX },
}

const live: Record<BuildState, { label: string; tone: string; icon: unknown; spin?: boolean }> = {
  waiting: { label: 'waiting', tone: 'muted', icon: Clock },
  queued: { label: 'queued', tone: 'muted', icon: Clock },
  building: { label: 'building', tone: 'warning', icon: LoaderCircle, spin: true },
  built: { label: 'built', tone: 'success', icon: Hammer },
  stored: { label: 'already built', tone: 'success', icon: CircleCheck },
  failed: { label: 'failed', tone: 'danger', icon: OctagonX },
}

const meta = computed(() => (props.launched ? done : ahead))
/** Each spacecraft's live build state: a launched run's, or a build started ahead of one. */
const states = computed<Record<string, BuildState> | null>(() => {
  if (props.progress) return Object.fromEntries(Object.entries(props.progress).map(([v, p]) => [v, p.state]))
  return props.launched ? (props.builds ?? null) : null
})
const tracked = computed(() => !!states.value && Object.keys(states.value).length > 0)

/** The badge for one spacecraft: its live build state when the run reports one. */
function badge(v: VehiclePlan): { label: string; tone: string; icon: unknown; spin?: boolean } {
  const state = tracked.value ? states.value?.[v.vehicle] : undefined
  return state ? live[state] : meta.value[v.status]
}

const tally = computed(() => {
  const c: Record<BuildState, number> = { waiting: 0, queued: 0, building: 0, built: 0, stored: 0, failed: 0 }
  for (const state of Object.values(states.value ?? {})) c[state] += 1
  return c
})
const nowBuilding = computed(() =>
  Object.entries(states.value ?? {})
    .filter(([, s]) => s === 'building')
    .map(([v]) => v),
)

const building = computed(
  () => props.plan?.vehicles.filter((v) => v.status === 'build' || v.status === 'rebuild').length ?? 0,
)

function short(hash: string | null): string {
  return hash ? hash.slice(0, 12) : '—'
}
</script>

<template>
  <section class="firmware">
    <div class="panel-title">
      <Cpu />Flight software
      <button
        v-if="!compact"
        class="btn btn-ghost btn-icon btn-sm refresh"
        aria-label="Recheck firmware"
        :disabled="loading"
        @click="emit('refresh')"
      >
        <LoaderCircle v-if="loading" class="spin" />
        <RefreshCw v-else />
      </button>
    </div>
    <p v-if="error" class="error">{{ error }}</p>
    <p v-else-if="!plan" class="faint">{{ loading ? 'Checking builds…' : 'Shown once the scenario is valid.' }}</p>
    <template v-else>
      <p v-if="stale" class="stale faint">Out of date: rechecked when the scenario is valid.</p>
      <p v-if="tracked" class="lead" :class="tally.failed ? 'bad' : tally.built + tally.stored === plan.vehicles.length ? 'ok' : 'warn'">
        <template v-if="tally.failed">{{ tally.failed }} of {{ plan.vehicles.length }} builds failed.</template>
        <template v-else-if="tally.built + tally.stored === plan.vehicles.length">
          All {{ plan.vehicles.length }} builds ready: {{ tally.built }} just built, {{ tally.stored }} already in the
          store.
        </template>
        <template v-else>
          <template v-if="nowBuilding.length">Building {{ nowBuilding.join(', ') }}. </template>
          {{ tally.built + tally.stored }} of {{ plan.vehicles.length }} ready<template v-if="tally.queued">,
            {{ tally.queued }} queued</template><template v-if="tally.waiting">, {{ tally.waiting }} waiting</template>.
        </template>
      </p>
      <p v-else class="lead" :class="plan.needs_build ? 'warn' : 'ok'">
        <template v-if="plan.needs_build && launched">
          The firmware service compiled {{ building }} of {{ plan.vehicles.length }} builds before boot.
        </template>
        <template v-else-if="plan.needs_build">
          {{ building }} of {{ plan.vehicles.length }} builds to compile before flight.
        </template>
        <template v-else>
          Every spacecraft {{ launched ? 'booted' : 'boots' }} a build the firmware service already holds.
        </template>
      </p>
      <ul :class="{ dim: stale, scroll: compact }">
        <li v-for="v in plan.vehicles" :key="v.vehicle" class="vehicle">
          <div class="row">
            <component :is="badge(v).icon" class="icon" :class="[badge(v).tone, { spin: badge(v).spin }]" />
            <span class="mono name">{{ v.vehicle }}</span>
            <span class="badge" :class="badge(v).tone === 'muted' ? '' : `badge-${badge(v).tone}`">{{ badge(v).label }}</span>
          </div>
          <div
            v-if="progress?.[v.vehicle]?.state === 'building'"
            class="bar"
            role="progressbar"
            :aria-label="`${v.vehicle} firmware build`"
            :aria-valuenow="Math.round(progress[v.vehicle].progress * 100)"
            aria-valuemin="0"
            aria-valuemax="100"
          >
            <span :style="{ width: `${Math.max(3, progress[v.vehicle].progress * 100)}%` }" />
          </div>
          <p v-for="r in v.reasons" :key="r" class="reason">{{ r }}</p>
          <div v-if="!compact" class="apps">
            <span
              v-for="app in v.apps"
              :key="app"
              class="app mono"
              :class="{ added: v.apps_added.includes(app) }"
            >{{ app }}</span>
            <span v-for="app in v.apps_removed" :key="`-${app}`" class="app mono removed">{{ app }}</span>
          </div>
          <p v-if="!compact && v.predicted" class="hash faint mono" :title="`this build ${v.predicted}\nlast build ${v.stamped ?? 'none'}`">
            {{ short(v.stamped) }} → {{ short(v.predicted) }}
          </p>
        </li>
      </ul>
      <p v-for="n in plan.notes" :key="n" class="note faint">{{ n }}</p>
    </template>
  </section>
</template>

<style scoped>
.firmware {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
}
.panel-title svg {
  width: 13px;
  height: 13px;
}
.refresh {
  margin-left: auto;
}
.lead {
  margin: 0;
  font-size: 13px;
}
.lead.warn {
  color: var(--warning);
}
.lead.ok {
  color: var(--success);
}
ul {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
}
.vehicle {
  padding: var(--space-2) var(--space-3);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
}
.bar {
  height: 4px;
  margin-top: 6px;
  border-radius: 2px;
  background: var(--border);
  overflow: hidden;
}
.bar span {
  display: block;
  height: 100%;
  background: var(--warning);
  transition: width 0.8s ease;
}
.row {
  display: flex;
  align-items: center;
  gap: var(--space-2);
}
.name {
  flex: 1;
  font-weight: 500;
}
.icon {
  width: 15px;
  height: 15px;
}
.icon.success {
  color: var(--success);
}
.icon.warning {
  color: var(--warning);
}
.icon.danger {
  color: var(--danger);
}
.icon.muted {
  color: var(--text-faint);
}
.lead.bad {
  color: var(--danger);
}
ul.scroll {
  max-height: 320px;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding-right: 2px;
}
.reason {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--text-muted);
}
.apps {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: var(--space-2);
}
.app {
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--surface-2);
  color: var(--text-muted);
  font-size: 11px;
}
.app.added {
  background: var(--warning-soft);
  color: var(--warning);
}
.app.removed {
  background: var(--danger-soft);
  color: var(--danger);
  text-decoration: line-through;
}
.hash {
  margin: 6px 0 0;
  font-size: 11px;
}
.stale {
  margin: 0;
  font-size: 12px;
  font-style: italic;
}
.dim {
  opacity: 0.5;
}
.note {
  margin: 0;
  font-size: 12px;
}
.error {
  margin: 0;
  color: var(--danger);
  font-size: 13px;
}
</style>
