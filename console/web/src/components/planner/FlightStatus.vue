<script setup lang="ts">
// A plan on the live run: its burns as sent or refused, and how far the run is from it.
import { Undo2 } from 'lucide-vue-next'
import { computed } from 'vue'
import type { Predictions } from '@/composables/usePredictions'
import { firedLine } from '@/globe/route'
import { metres } from '@/globe/prediction'
import { formatElapsed } from '@/globe/time'

const props = defineProps<{ plans: Predictions; canAct: boolean }>()
const { shown, deviation, busy, withdraw } = props.plans
const flight = computed(() => shown.value?.flight ?? null)
/** Whether the live run is placed in the shown plan's spread. */
const inSpread = computed(() => deviation.value?.spacecraft.some((c) => c.sigmas != null) ?? false)
const FLIGHT = {
  flying: 'Flying on the live run',
  withdrawn: 'Withdrawn from the live run',
  held: 'Held: no more burns are sent',
  aborted: 'Aborted',
}
</script>

<template>
  <section v-if="flight" class="flight" aria-label="Plan on the live run">
    <div class="panel-title">{{ FLIGHT[flight.state] }}</div>
    <p class="hint faint">
      Committed at {{ formatElapsed(flight.t) }}, {{ flight.burns.length }} burns<template v-if="flight.state === 'withdrawn'"
        >; {{ flight.withdrawn ?? 0 }} not yet fired were dropped</template
      >.
    </p>
    <table v-if="deviation" class="compare">
      <thead>
        <tr><th>Live less plan</th><th>range</th><th>R</th><th>I</th><th>C</th><th v-if="inSpread">spread</th></tr>
      </thead>
      <tbody>
        <tr v-for="c in deviation.spacecraft" :key="c.spacecraft">
          <th>{{ c.spacecraft }}</th>
          <td class="mono">{{ metres(c.range_m) }}</td>
          <td v-for="(part, k) in c.ric_m" :key="k" class="mono faint">{{ metres(part) }}</td>
          <td v-if="inSpread" :class="{ 'error-text': c.inside === false }" title="Inside: where 99% of the spread's copies are">
            {{ c.inside == null ? '—' : c.inside ? 'inside' : 'outside' }}
          </td>
        </tr>
      </tbody>
    </table>
    <p v-else class="hint faint">The live run is outside the plan's window.</p>
    <ul v-if="flight.fired?.length" class="list">
      <li v-for="b in flight.fired" :key="`${b.maneuver}-${b.t}`" :class="{ 'error-text': b.refused }">{{ firedLine(b) }}</li>
    </ul>
    <div class="row">
      <slot />
      <button v-if="canAct && flight.state === 'flying'" class="btn btn-sm" :disabled="busy" @click="withdraw">
        <Undo2 />Withdraw burns not yet fired
      </button>
    </div>
  </section>
</template>

<style scoped>
.flight {
  display: grid;
  gap: 8px;
}
.hint {
  margin: 0;
  font-size: 12px;
}
.list {
  display: grid;
  gap: 4px;
  margin: 0;
  padding: 0;
  list-style: none;
  font-size: 12px;
}
.compare {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}
.compare th,
.compare td {
  padding: 2px 6px 2px 0;
  font-weight: normal;
  text-align: left;
  white-space: nowrap;
}
.compare thead th {
  color: var(--text-faint);
  font-size: 11px;
}
.row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.error-text {
  color: var(--danger);
}
</style>
