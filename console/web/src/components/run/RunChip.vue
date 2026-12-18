<script setup lang="ts">
/** A flying run's state and pace; with `canControl` it opens to pause, resume or pace the run. */
import { ChevronDown } from 'lucide-vue-next'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import type { RunRecord } from '@/api/types'
import { currentPace, paceLabel, statusLabel } from '@/components/run/status'
import TimeControls from '@/components/run/TimeControls.vue'

const props = defineProps<{ run: RunRecord; canControl?: boolean }>()
const emit = defineEmits<{ updated: [run: RunRecord] }>()

const open = ref(false)
const root = ref<HTMLElement | null>(null)
const paused = computed(() => props.run.clock?.paused === true)
const state = computed(() => {
  if (paused.value) return 'Paused'
  const label = statusLabel(props.run.status)
  return label.charAt(0).toUpperCase() + label.slice(1)
})
const pace = computed(() => paceLabel(currentPace(props.run)))

function onPointer(event: PointerEvent): void {
  if (root.value && !root.value.contains(event.target as Node)) open.value = false
}
function onKey(event: KeyboardEvent): void {
  if (event.key === 'Escape') open.value = false
}
function listen(on: boolean): void {
  const method = on ? 'addEventListener' : 'removeEventListener'
  window[method]('pointerdown', onPointer as EventListener)
  window[method]('keydown', onKey as EventListener)
}
watch(open, listen)
onBeforeUnmount(() => listen(false))
</script>

<template>
  <div ref="root" class="run-chip" :class="{ paused }">
    <button
      v-if="canControl"
      class="chip"
      :aria-expanded="open"
      aria-haspopup="dialog"
      title="The run's state and pace: open to pause, resume or pace the run"
      @click="open = !open"
    >
      <span class="dot" :class="{ pulse: !paused }" />{{ state }}<span class="pace mono">{{ pace }}</span><ChevronDown />
    </button>
    <span v-else class="chip" title="The run's state and pace">
      <span class="dot" :class="{ pulse: !paused }" />{{ state }}<span class="pace mono">{{ pace }}</span>
    </span>
    <div v-if="open" class="menu" role="dialog" aria-label="Run controls">
      <p class="note">Changes the run itself, for everyone watching it.</p>
      <TimeControls :run="run" noun="run" small @updated="emit('updated', $event)" />
    </div>
  </div>
</template>

<style scoped>
.run-chip {
  position: relative;
  --tone: var(--success);
}
.run-chip.paused {
  --tone: var(--warning);
}
.chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 24px;
  padding: 0 10px;
  border: 1px solid color-mix(in srgb, var(--tone) 40%, transparent);
  border-radius: 999px;
  background: color-mix(in srgb, var(--tone) 12%, transparent);
  color: var(--tone);
  font: inherit;
  font-size: 12px;
  font-weight: 600;
  white-space: nowrap;
}
button.chip {
  cursor: pointer;
}
button.chip:hover {
  background: color-mix(in srgb, var(--tone) 22%, transparent);
}
.pace {
  font-weight: 500;
  opacity: 0.85;
}
.chip svg {
  width: 13px;
  height: 13px;
}
.menu {
  position: absolute;
  z-index: 10;
  top: calc(100% + 8px);
  left: 0;
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  padding: var(--space-3);
  border: 1px solid rgba(255, 255, 255, 0.12);
  border-radius: 10px;
  background: rgba(14, 16, 24, 0.96);
  box-shadow: 0 8px 24px rgba(0, 0, 0, 0.5);
}
.note {
  margin: 0;
  font-size: 11.5px;
  color: var(--text-faint);
  white-space: nowrap;
}
</style>
