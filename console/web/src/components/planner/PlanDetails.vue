<script setup lang="ts">
// A finished prediction in full, as tables: goals, burns, rules, what comes next, what the
// ground knows, and the plan beside its coast.
import { CircleCheck, CircleX, TriangleAlert } from 'lucide-vue-next'
import { computed } from 'vue'
import type { Predictions } from '@/composables/usePredictions'
import { knowledgeLine, metres, when } from '@/globe/prediction'
import { correctionLines, driftLines, goalText, navigationLines, violationLines } from '@/globe/route'
import { formatElapsed } from '@/globe/time'

const props = defineProps<{ plans: Predictions }>()
const { shown, lines, comparison, coastOfPlan } = props.plans
const summary = computed(() => shown.value!.summary!)
const route = computed(() => summary.value.route ?? null)
const safety = computed(() => summary.value.safety ?? null)
const broken = computed(() => (safety.value ? violationLines(safety.value) : []))
const adrift = computed(() => (safety.value ? driftLines(safety.value) : []))
const corrections = computed(() => (route.value ? correctionLines(route.value) : []))
const coarse = computed(() => (route.value ? navigationLines(route.value) : []))
const ENDED = { complete: '', fuel: 'fuel ran out', window: 'cut by the window', limit: 'stopped at the longest burn' }
</script>

<template>
  <div class="details">
    <section v-if="route">
      <div class="panel-title">Goals</div>
      <table>
        <thead>
          <tr><th /><th>place</th><th>arrives</th><th class="num">off by</th><th /></tr>
        </thead>
        <tbody>
          <template v-for="(g, i) in route.goals" :key="i">
            <tr>
              <td class="faint">{{ i + 1 }}</td>
              <td>{{ goalText(g) }}<span v-if="g.hops > 1" class="faint"> in {{ g.hops }} hops</span></td>
              <td>{{ formatElapsed(g.arrive_t) }}</td>
              <td class="num">{{ g.unit === 'deg' ? `${g.miss.toFixed(3)}°` : metres(g.miss) }}</td>
              <td :class="g.met ? 'good' : 'bad'">
                <component :is="g.met ? CircleCheck : CircleX" :aria-label="g.met ? 'met' : 'not met'" />
              </td>
            </tr>
            <tr v-if="g.hold_s > 0" class="sub">
              <td />
              <td colspan="4">{{ g.gate ? 'Go/no-go by' : 'Hold to' }} {{ formatElapsed(g.depart_t) }}</td>
            </tr>
          </template>
        </tbody>
      </table>
      <div v-if="coarse.length" class="note warn">
        <TriangleAlert />
        <div>
          The copy flies as if the ground were exactly right. From its errors alone:
          <p v-for="line in coarse" :key="line">{{ line }}</p>
        </div>
      </div>
      <p v-if="corrections.length" class="hint">
        Corrections, each sized when it is due and flown only if it is needed.
        <template v-for="line in corrections" :key="line"><br />{{ line }}</template>
      </p>
    </section>

    <section v-if="safety && (broken.length || adrift.length)">
      <div class="panel-title">Approach rules</div>
      <div v-for="line in broken" :key="line" class="note bad"><CircleX />{{ line }}</div>
      <div v-if="adrift.length" class="note warn">
        <TriangleAlert />
        <div>If thrust stops, the drift is not clear from:<p v-for="line in adrift" :key="line">{{ line }}</p></div>
      </div>
    </section>

    <section v-if="summary.maneuvers?.length">
      <div class="panel-title">Burns</div>
      <table>
        <thead>
          <tr><th>at</th><th>vehicle</th><th class="num">Δv m/s</th><th class="num">lasts</th><th class="num">fuel</th></tr>
        </thead>
        <tbody>
          <template v-for="(m, i) in summary.maneuvers" :key="i">
            <tr>
              <td>{{ formatElapsed(m.t) }}</td>
              <td>{{ m.spacecraft }}</td>
              <td class="num" :title="`${m.planned_mps.toFixed(3)} m/s planned`">{{ m.delivered_mps.toFixed(3) }}</td>
              <td class="num">{{ m.method === 'impulse' ? 'impulse' : `${m.duration_s.toFixed(1)} s` }}</td>
              <td class="num">{{ m.fuel_kg ? `${m.fuel_kg.toFixed(3)} kg` : '—' }}</td>
            </tr>
            <tr v-if="ENDED[m.ended]" class="sub bad"><td /><td colspan="4">{{ ENDED[m.ended] }}: {{ m.planned_mps.toFixed(3) }} planned</td></tr>
          </template>
        </tbody>
      </table>
    </section>

    <section v-if="comparison.length">
      <div class="panel-title">Beside the coast of {{ coastOfPlan?.id }}</div>
      <table>
        <thead>
          <tr><th /><th>plan</th><th>coast</th></tr>
        </thead>
        <tbody>
          <tr v-for="row in comparison" :key="row.what">
            <td class="faint">{{ row.what }}</td>
            <td>{{ row.plan }}</td>
            <td class="faint">{{ row.coast }}</td>
          </tr>
        </tbody>
      </table>
    </section>

    <details>
      <summary>Passes, eclipses and approaches ({{ lines.length }})</summary>
      <ul>
        <li v-if="!lines.length" class="faint">None in the window.</li>
        <li v-for="(line, i) in lines" :key="i">
          {{ when(line.at, 'under way') }} {{ line.what }} · <span class="faint">{{ line.who }}</span>
          <span v-if="line.until !== line.at" class="faint"> until {{ when(line.until, 'past the window') }}</span>
        </li>
      </ul>
    </details>
    <details v-if="summary.start === 'estimate'">
      <summary>What the ground knows</summary>
      <ul>
        <li v-for="(known, name) in summary.ground" :key="name">{{ name }}: <span class="faint">{{ knowledgeLine(known) }}</span></li>
      </ul>
    </details>
  </div>
</template>

<style scoped>
.details,
section {
  display: grid;
  gap: 8px;
}
.details {
  gap: 18px;
}
table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
}
th,
td {
  padding: 4px 8px 4px 0;
  font-weight: normal;
  text-align: left;
  vertical-align: top;
}
thead th {
  font-size: 11px;
  color: var(--text-faint);
}
tbody tr:not(.sub) td {
  border-top: 1px solid var(--border);
}
.num {
  text-align: right;
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}
.sub td {
  padding-top: 0;
  font-size: 12px;
  color: var(--text-muted);
}
.sub.bad td {
  color: var(--danger);
}
.good {
  color: var(--success);
}
.bad {
  color: var(--danger);
}
.warn {
  color: var(--warning);
}
svg {
  width: 15px;
  height: 15px;
  flex: none;
  margin-top: 2px;
}
.note {
  display: flex;
  gap: 8px;
  font-size: 12.5px;
  line-height: 1.45;
}
.note p {
  margin: 4px 0 0;
}
.hint {
  margin: 0;
  font-size: 12px;
  color: var(--text-muted);
}
summary {
  font-size: 12.5px;
  color: var(--text-muted);
  cursor: pointer;
}
ul {
  display: grid;
  gap: 4px;
  margin: 8px 0 0;
  padding: 0;
  list-style: none;
  font-size: 12px;
}
</style>
