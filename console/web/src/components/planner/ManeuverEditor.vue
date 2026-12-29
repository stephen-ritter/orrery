<script setup lang="ts">
// The burns being written by hand: each one's vehicle, time, method, frame and Δv.
import { LoaderCircle, X } from 'lucide-vue-next'
import { computed } from 'vue'
import SelectBox from '@/components/ui/SelectBox.vue'
import { FRAMES, MAX_MANEUVERS, METHODS, type Predictions } from '@/composables/usePredictions'

const props = defineProps<{ plans: Predictions; craft: string[] }>()
const { draft, draftFrom, draftError, addManeuver, predictPlan, busy } = props.plans
const names = computed(() => props.craft.map((n) => ({ value: n, label: n })))

function cancel(): void {
  draft.value = null
}
function remove(i: number): void {
  draft.value?.splice(i, 1)
}
</script>

<template>
  <section v-if="draft" class="plan" aria-label="Burns">
    <div class="panel-title">Burns from {{ draftFrom }}'s snapshot</div>
    <div v-for="(m, i) in draft" :key="i" class="maneuver">
      <div class="row">
        <SelectBox v-model="m.spacecraft" :options="names" aria-label="Spacecraft" />
        <input v-model="m.at" class="field mono" aria-label="Run time" title="Run time, as T+m:ss or h:mm:ss" />
        <button class="btn btn-ghost btn-icon btn-sm" aria-label="Remove this maneuver" title="Remove" @click="remove(i)">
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
      <button class="btn btn-ghost btn-sm" @click="cancel">Cancel</button>
    </div>
    <p class="hint faint">
      Each plan is flown in a copy from the same snapshot. Thruster burns use the vehicle's own thrusters and tank, the
      attitude held by an ideal controller; RIC is the vehicle's own frame at the maneuver.
    </p>
  </section>
</template>

<style scoped>
.plan {
  display: grid;
  gap: 8px;
}
.maneuver {
  display: grid;
  gap: 6px;
  padding: 8px 0;
  border-top: 1px solid var(--border);
}
.row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.maneuver .row {
  flex-wrap: nowrap;
}
.field {
  flex: 1;
  min-width: 0;
  width: 100%;
  height: 32px;
  padding: 3px 8px;
  font-size: 13px;
  color: inherit;
  background: transparent;
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-sm);
}
.dv label {
  display: flex;
  flex: 1;
  align-items: center;
  gap: 4px;
  min-width: 0;
}
.hint {
  margin: 0;
  font-size: 12px;
}
.error-text {
  color: var(--danger);
}
</style>
