<script setup lang="ts">
/** A run's applied commands with their ticks, then what has yet to fire: set for later, and the scenario's. */
import { ListOrdered, X } from 'lucide-vue-next'
import { computed, ref } from 'vue'
import { api } from '@/api/client'
import type { RunTimeline } from '@/api/types'
import { describeAction, describeEvent, describeScheduled } from '@/components/run/instructor'
import { useToasts } from '@/stores/toasts'

/** `cancelIn` is the flying run whose waiting commands may be cancelled here; `duration` is when it ends. */
const props = defineProps<{ timeline: RunTimeline; cancelIn?: string; duration?: number | null }>()
const emit = defineEmits<{ changed: [] }>()
const toasts = useToasts()
const busy = ref(false)
const waiting = computed(() => (props.timeline.queued ?? []).filter((q) => q.state === 'waiting'))

async function cancel(run: string, id: string): Promise<void> {
  busy.value = true
  try {
    await api.inject(run, { kind: 'cancel', id })
    emit('changed')
  } catch (err) {
    toasts.error(err, `cancel ${id} failed`)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="timeline">
    <div class="panel-title"><ListOrdered />Event timeline</div>
    <p v-if="!timeline.events.length && !timeline.scheduled.length" class="faint">
      No commands yet. Commands, faults, link modes and notes appear here with the tick they applied at.
    </p>
    <ol class="list mono">
      <li v-for="(event, i) in timeline.events" :key="`e${i}`" class="entry">
        <span class="tick">tick {{ event.tick }}</span>
        <span class="time faint">t={{ event.sim_time_s.toFixed(1) }} s</span>
        <span class="badge" :class="event.source === 'scenario' ? 'badge-info' : 'badge-warning'">{{ event.source }}</span>
        <span class="kind">{{ event.kind }}</span>
        <span class="what">{{ describeEvent(event) }}</span>
      </li>
      <li v-for="entry in waiting" :key="entry.id" class="entry waiting">
        <span class="tick">waiting</span>
        <span class="time">t={{ entry.at.toFixed(1) }} s</span>
        <span class="what">{{ describeAction(entry.action) }}</span>
        <span v-if="duration && entry.at > duration" class="badge badge-warning">after the run ends</span>
        <button
          v-if="cancelIn"
          class="btn btn-ghost btn-icon tiny"
          :disabled="busy"
          :aria-label="`Cancel ${entry.id}`"
          title="Cancel"
          @click="cancel(cancelIn, entry.id)"
        >
          <X />
        </button>
      </li>
      <li v-for="entry in timeline.scheduled.filter((s) => !s.fired)" :key="`s${entry.index}`" class="entry faint">
        <span class="tick">pending</span>
        <span class="what">{{ describeScheduled(entry) }}</span>
      </li>
    </ol>
  </div>
</template>

<style scoped>
.timeline {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
}
.panel-title {
  display: flex;
  align-items: center;
  gap: 6px;
}
.panel-title svg {
  width: 14px;
  height: 14px;
}
.list {
  margin: 0;
  padding: 0;
  list-style: none;
  max-height: 240px;
  overflow: auto;
  font-size: 12px;
}
.entry {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  padding: 2px 0;
}
.tiny {
  padding: 0;
  height: 16px;
  width: 16px;
}
.tiny svg {
  width: 12px;
  height: 12px;
}
.tick {
  min-width: 80px;
}
.time {
  min-width: 90px;
}
.kind {
  min-width: 44px;
}
</style>
