<script setup lang="ts">
/** Pause, resume and pace for a flying run; each applies at the world's next tick. */
import { Pause, Play } from 'lucide-vue-next'
import { computed, ref } from 'vue'
import { api } from '@/api/client'
import type { RunRecord } from '@/api/types'
import { currentPace, PACE_CHOICES, paceLabel } from '@/components/run/status'
import SelectBox from '@/components/ui/SelectBox.vue'
import { useToasts } from '@/stores/toasts'

const props = defineProps<{
  run: RunRecord
  /** Names what the buttons act on: `Pause run` rather than `Pause`. */
  noun?: string
  small?: boolean
}>()
const emit = defineEmits<{ updated: [run: RunRecord] }>()
const toasts = useToasts()
const busy = ref(false)

const paused = computed(() => props.run.clock?.paused ?? false)
const flying = computed(() => props.run.status === 'flying')
const suffix = computed(() => (props.noun ? ` ${props.noun}` : ''))

const paceOptions = computed(() => {
  const now = currentPace(props.run) ?? 0
  const values: number[] = PACE_CHOICES.includes(now as (typeof PACE_CHOICES)[number])
    ? [...PACE_CHOICES]
    : [...PACE_CHOICES.slice(0, -1), now, 0].sort((a, b) => (a || Infinity) - (b || Infinity))
  return values.map((value) => ({ value, label: paceLabel(value) }))
})

async function apply(action: () => Promise<RunRecord>, failure: string): Promise<void> {
  busy.value = true
  try {
    emit('updated', await action())
  } catch (err) {
    toasts.error(err, failure)
  } finally {
    busy.value = false
  }
}

const pace = computed<number>({
  get: () => currentPace(props.run) ?? 0,
  set: (value) =>
    void apply(() => api.setPace(props.run.id, value === 0 ? null : value), 'Pace change failed'),
})

function toggle(): void {
  void apply(
    () => (paused.value ? api.resumeRun(props.run.id) : api.pauseRun(props.run.id)),
    paused.value ? 'Resume failed' : 'Pause failed',
  )
}
</script>

<template>
  <div class="time-controls">
    <button
      class="btn"
      :class="{ 'btn-primary': paused, 'btn-sm': small }"
      :disabled="busy || !flying"
      :title="flying ? 'Applies at the next tick' : 'Time control is available while flying'"
      @click="toggle"
    >
      <template v-if="paused"><Play />Resume{{ suffix }}</template>
      <template v-else><Pause />Pause{{ suffix }}</template>
    </button>
    <SelectBox
      v-model="pace"
      :options="paceOptions"
      :disabled="busy || !flying"
      :aria-label="noun ? `Pace of the ${noun}` : 'Pace'"
      :title="`${noun ? `Pace of the ${noun}` : 'Pace'}: simulated seconds per wall second`"
    />
  </div>
</template>

<style scoped>
.time-controls {
  display: flex;
  align-items: center;
  gap: var(--space-2);
}
</style>
