<script setup lang="ts">
// Many copies of the shown prediction, each with different errors in what the ground knows:
// where they end up about it, and the range 90% of them stay in.
import { X } from 'lucide-vue-next'
import { computed } from 'vue'
import SelectBox from '@/components/ui/SelectBox.vue'
import { COPIES, type Predictions } from '@/composables/usePredictions'
import { keptOut, scattered } from '@/globe/prediction'
import { formatElapsed } from '@/globe/time'
import SpreadPlot from './SpreadPlot.vue'

const props = defineProps<{ plans: Predictions; canPredict: boolean }>()
const { shown, spreading, copies, busy, flySpread, dropSpread } = props.plans
const spread = computed(() => shown.value?.spread ?? null)
const pairs = computed(() => spread.value?.found?.pairs.filter((p) => p.miss_m.p95 > 0.001) ?? [])
</script>

<template>
  <div class="spread">
    <p v-if="shown?.summary?.start !== 'estimate'" class="faint">
      This prediction starts from the truth, so the ground has nothing wrong to spread. Predict from what the ground knows.
    </p>
    <template v-else>
      <div class="row">
        <template v-if="spread?.state === 'running'">
          <progress :value="spread.done" :max="spread.copies" aria-label="Copies flown" />
          <span class="faint">{{ spread.done }} of {{ spread.copies }} copies flown</span>
          <button v-if="canPredict" class="btn btn-ghost btn-sm" :disabled="busy" @click="dropSpread"><X />Cancel</button>
        </template>
        <template v-else>
          <p class="faint about">
            {{ spread ? 'Each dot is one copy; the cross is the prediction.' : 'Fly many copies, each with different errors in what the ground knows, to see how far the live run may miss.' }}
          </p>
          <template v-if="canPredict">
            <SelectBox v-model="copies" :options="COPIES" aria-label="How many copies to fly" />
            <button
              class="btn btn-sm"
              :class="{ 'btn-primary': !spread }"
              :disabled="busy || !!spreading"
              :title="spreading ? `${spreading.id}'s spread is being flown` : 'Fly the copies beside the run, at low priority'"
              @click="flySpread"
            >
              {{ spread ? 'Fly it again' : 'Fly the spread' }}
            </button>
          </template>
        </template>
      </div>
      <p v-if="spread?.state === 'failed'" class="error-text">{{ spread.error || 'The spread failed.' }}</p>
      <template v-if="spread?.found">
        <ul v-if="spread.found.keep_out.length" class="list">
          <li v-for="k in keptOut(spread.found)" :key="k.line" :class="{ 'error-text': k.entered }">{{ k.line }}</li>
        </ul>
        <div class="columns">
          <div class="plots">
            <figure v-for="p in pairs" :key="`${p.a}-${p.b}`">
              <figcaption>{{ p.b }} relative to {{ p.a }}, off the prediction at {{ formatElapsed(p.t) }}</figcaption>
              <SpreadPlot :misses="p.miss_ric_m" :who="`${p.b} relative to ${p.a}`" />
            </figure>
          </div>
          <div class="numbers"><table>
            <thead>
              <tr><th>{{ spread.found.copies }} copies</th><th>5%</th><th>median</th><th>95%</th></tr>
            </thead>
            <tbody>
              <tr v-for="(row, i) in scattered(spread.found)" :key="i">
                <th>{{ row.what }}</th>
                <td class="faint">{{ row.low }}</td>
                <td>{{ row.mid }}</td>
                <td class="faint">{{ row.high }}</td>
              </tr>
            </tbody>
          </table></div>
        </div>
      </template>
    </template>
  </div>
</template>

<style scoped>
.spread {
  display: flex;
  flex-direction: column;
  gap: 10px;
  height: 100%;
  overflow: auto;
}
p {
  margin: 0;
  font-size: 12.5px;
}
.row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}
.row :deep(select) {
  width: auto;
}
.about {
  flex: 1;
  min-width: 240px;
}
progress {
  flex: 1;
  height: 6px;
  accent-color: var(--accent);
}
.list {
  margin: 0;
  padding: 0;
  list-style: none;
  font-size: 12.5px;
}
.columns {
  display: grid;
  flex: 1;
  grid-template: minmax(0, 1fr) / minmax(0, 1.4fr) minmax(300px, 1fr);
  gap: 16px;
  min-height: 0;
}
.numbers {
  overflow: auto;
}
.plots {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-height: 0;
  overflow: auto;
}
figure {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-height: 220px;
  margin: 0;
}
figcaption {
  font-size: 12px;
  color: var(--text-muted);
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
  border-bottom: 1px solid var(--border);
}
td {
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}
thead th {
  color: var(--text-faint);
}
.error-text {
  color: var(--danger);
}
@container (max-width: 760px) {
  .columns {
    grid-template: auto auto / minmax(0, 1fr);
  }
  .plots {
    overflow: visible;
  }
}
</style>
