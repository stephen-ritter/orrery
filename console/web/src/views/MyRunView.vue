<script setup lang="ts">
import { CircleAlert, Satellite, Target } from 'lucide-vue-next'
import { computed, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { api } from '@/api/client'
import type { Briefing, CrewRun } from '@/api/types'
import GradePanel from '@/components/run/GradePanel.vue'
import PortsTable, { type PortRow } from '@/components/run/PortsTable.vue'
import { formatDuration, formatTime, statusLabel, statusTone } from '@/components/run/status'
import { useEventStream } from '@/composables/useEventStream'
import { isActive } from '@/stores/runs'

const props = defineProps<{ id: string }>()
const brief = ref<Briefing | null>(null)
const run = ref<CrewRun | null>(null)
const error = ref<string | null>(null)

async function load(): Promise<void> {
  brief.value = null
  error.value = null
  try {
    brief.value = await api.myBriefing(props.id)
    run.value = brief.value
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  }
}
watch(() => props.id, load, { immediate: true })

const streamUrl = computed(() => (brief.value && isActive(brief.value.status) ? api.myRunEventsUrl(props.id) : null))
useEventStream(streamUrl, { status: (data) => (run.value = data as CrewRun) })

const active = computed(() => !!run.value && isActive(run.value.status))
const clock = computed(() => {
  const c = run.value?.clock
  if (!c || c.sim_time_s === null) return null
  const pace = c.pace === null ? 'unpaced' : `${c.pace}×`
  return `${c.paused ? 'paused' : pace} at t = ${formatDuration(c.sim_time_s)}`
})

/** The crew member's spacecraft no ground station sees. */
const unseen = computed(() => Object.entries(run.value?.access ?? {}).filter(([, seen]) => seen === false).map(([name]) => name))

/** Each of the crew member's spacecraft with its target and ground ports. */
function portRows(seen: CrewRun): PortRow[] {
  return Object.entries(seen.targets).map(([name, target]) => ({
    name,
    target,
    ports: seen.ports?.[name] ?? { downlink: NaN, uplink: NaN, cfdp: NaN },
  }))
}
</script>

<template>
  <div class="page">
    <p v-if="error" class="notice error"><CircleAlert />{{ error }}</p>
    <template v-else-if="brief && run">
      <div class="page-header">
        <div>
          <p class="crumbs"><RouterLink to="/mine">My runs</RouterLink></p>
          <h1>{{ run.title || run.stem }}</h1>
          <p>
            <span class="badge" :class="statusTone(run.status)">
              <span v-if="active && !run.clock?.paused" class="dot pulse" />{{ statusLabel(run.status) }}
            </span>
            <span class="faint"> started {{ formatTime(run.created) }}</span>
            <span v-if="clock" class="faint mono"> · {{ clock }}</span>
            <span v-if="run.duration" class="faint"> · {{ formatDuration(run.duration) }} simulated</span>
          </p>
        </div>
      </div>

      <section class="card">
        <div class="panel-title"><Satellite />Your spacecraft</div>
        <PortsTable :rows="portRows(run)" />
        <p v-if="run.status === 'flying' && unseen.length" class="notice warning" role="status">
          <CircleAlert />No ground station sees {{ unseen.join(' or ') }}: telemetry returns at the next pass.
        </p>
        <p class="faint hint">
          Command and monitor these targets in COSMOS; each interface dials orrery's address on the ports shown.
        </p>
      </section>

      <section class="card">
        <div class="panel-title"><Target />Objectives</div>
        <ul v-if="brief.objectives.length" class="objectives">
          <li v-for="o in brief.objectives" :key="o.id">
            <span class="mono strong">{{ o.id }}</span>
            <span v-if="o.required" class="badge badge-warning">required</span>
            <span class="faint mono">{{ o.vehicle }}</span>
            <div>{{ o.description }}</div>
          </li>
        </ul>
        <p v-else class="faint">This run sets no objectives for your spacecraft.</p>
      </section>

      <section v-if="!active" class="card">
        <GradePanel :flight="run.id" :load="() => api.myResult(props.id)" />
      </section>
    </template>
  </div>
</template>

<style scoped>
.card + .card {
  margin-top: var(--space-4);
}
.crumbs {
  margin: 0 0 var(--space-1);
  font-size: 12px;
}
.hint {
  margin: var(--space-2) 0 0;
  font-size: 12px;
}
.objectives {
  list-style: none;
  margin: var(--space-2) 0 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
}
.objectives li > span + span {
  margin-left: var(--space-2);
}
.notice {
  display: flex;
  gap: var(--space-2);
  align-items: center;
}
.notice.error {
  color: var(--danger);
}
.notice.warning {
  color: var(--warning);
}
</style>
