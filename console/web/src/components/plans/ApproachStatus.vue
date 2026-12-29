<script setup lang="ts">
// The live run against its approach rules: range and closing speed, whether a drift from here
// stays clear, the call at a flying route's hold, and the abort.
import { CircleCheck, CircleHelp, CircleX, OctagonX } from 'lucide-vue-next'
import { computed, ref } from 'vue'
import Modal from '@/components/ui/Modal.vue'
import type { ApproachWatch } from '@/composables/useApproach'
import { metres } from '@/globe/prediction'
import { RULES } from '@/globe/route'
import { formatElapsed } from '@/globe/time'

const props = defineProps<{ approach: ApproachWatch; canAct: boolean }>()
const { safety, board, waiting, open, now, aborted, busy, error, call, abort } = props.approach

const aborting = ref<string | null>(null)
const calling = ref<'go' | 'no-go' | null>(null)
const red = computed(() => board.value.filter((l) => l.ok === false))
const vehicles = computed(() => [...new Set(safety.value?.pairs.map((p) => p.spacecraft) ?? [])])
const retreat = computed(() => safety.value?.pairs.find((p) => p.spacecraft === aborting.value)?.abort)

function confirmAbort(): void {
  const vehicle = aborting.value
  aborting.value = null
  if (vehicle) void abort(vehicle)
}
function decide(what: 'go' | 'no-go'): void {
  if (what === 'no-go' || red.value.length) calling.value = what
  else void call(what)
}
function confirmCall(): void {
  const what = calling.value
  calling.value = null
  if (what) void call(what)
}
</script>

<template>
  <section v-if="safety || waiting || aborted" class="status" aria-label="Live approach">
    <div v-if="safety" class="panel-title">Live approach at {{ formatElapsed(safety.t) }}</div>
    <div v-for="p in safety?.pairs ?? []" :key="`${p.spacecraft}-${p.around}`" class="pair">
      <div class="figures">
        <span>{{ p.spacecraft }} to {{ p.around }}</span>
        <span class="mono">{{ metres(p.range_m) }}</span>
        <span class="mono" :class="{ bad: p.broken.includes('speed') }">
          {{ p.closing_mps >= 0 ? 'closing' : 'opening' }} {{ Math.abs(p.closing_mps).toFixed(3) }} m/s<template
            v-if="p.limit_mps !== null"
          >
            of {{ p.limit_mps }}</template
          >
        </span>
      </div>
      <p v-for="rule in p.broken" :key="rule" class="note bad"><CircleX />{{ RULES[rule] }}</p>
      <p v-if="p.drift.clear" class="note good">
        <CircleCheck />If thrust stops now, it stays clear: nearest {{ metres(p.drift.nearest_m) }}
      </p>
      <p v-else class="note bad">
        <CircleX />If thrust stops now, it comes within {{ metres(p.drift.nearest_m) }}<template v-if="p.drift.enters_s">
          , past the limit in {{ formatElapsed(p.drift.enters_s).replace('T+', '') }}</template
        >
      </p>
    </div>

    <div v-if="waiting" class="gate">
      <div class="panel-title">
        Goal {{ waiting.goal }}:
        {{ open ? `go or no-go by ${formatElapsed(waiting.by)}` : `hold opens at ${formatElapsed(waiting.t)}` }}
      </div>
      <ul class="board">
        <li v-for="line in board" :key="line.id + line.label" :class="{ bad: line.ok === false }">
          <CircleCheck v-if="line.ok" class="good" />
          <CircleX v-else-if="line.ok === false" />
          <CircleHelp v-else class="faint" />
          <span>{{ line.label }}</span>
          <span class="mono faint">{{ line.value }}</span>
        </li>
      </ul>
      <div v-if="canAct" class="row">
        <button class="btn btn-sm btn-primary" :disabled="!open || busy" @click="decide('go')">Go</button>
        <button class="btn btn-sm" :disabled="!open || busy" @click="decide('no-go')">No-go</button>
        <span v-if="open && now !== null" class="faint small">{{ Math.max(0, Math.round(waiting.by - now)) }} s left</span>
      </div>
    </div>

    <p v-if="aborted" class="note" :class="aborted.problem ? 'bad' : 'good'">
      Aborted: {{ aborted.dropped }} burns dropped<template v-if="aborted.stopped">, the burn stopped</template
      ><template v-if="aborted.retreat?.size_mps">, retreating at {{ aborted.retreat.size_mps.toFixed(2) }} m/s</template
      ><template v-else-if="aborted.retreat">; the drift is already clear</template
      ><template v-if="aborted.problem">. No retreat was flown: {{ aborted.problem }}</template>
    </p>
    <p v-if="error" class="note bad">{{ error }}</p>
    <div v-if="canAct && vehicles.length" class="row">
      <button v-for="v in vehicles" :key="v" class="btn btn-sm btn-danger" :disabled="busy" @click="aborting = v">
        <OctagonX />Abort {{ v }}
      </button>
    </div>

    <Modal :open="!!aborting" :title="`Abort ${aborting ?? ''}`" @close="aborting = null">
      <p>Every planned burn is dropped, a burn in progress is stopped, and the retreat is worked out again as it is sent.</p>
      <p v-if="retreat?.error" class="bad">No retreat from here: {{ retreat.error }}. The burns are dropped and stopped all the same.</p>
      <p v-else-if="retreat?.size_mps">
        From here it would be {{ retreat.size_mps.toFixed(2) }} m/s, staying {{ metres(retreat.nearest_m ?? 0) }} away or more.
      </p>
      <p v-else-if="retreat">From here no burn is needed: the drift is clear.</p>
      <template #footer>
        <button class="btn" @click="aborting = null">Cancel</button>
        <button class="btn btn-danger" @click="confirmAbort"><OctagonX />Abort</button>
      </template>
    </Modal>

    <Modal :open="!!calling" :title="calling === 'go' ? 'Go with red lines' : 'No-go'" @close="calling = null">
      <template v-if="calling === 'go'">
        <p>These are red:</p>
        <ul class="board">
          <li v-for="line in red" :key="line.id" class="bad"><CircleX />{{ line.label }}: {{ line.value }}</li>
        </ul>
        <p>The call and the board are kept in the flight's record.</p>
      </template>
      <p v-else>The burns after this hold are dropped. You can plan the rest again from where the run is.</p>
      <template #footer>
        <button class="btn" @click="calling = null">Cancel</button>
        <button class="btn btn-primary" @click="confirmCall">{{ calling === 'go' ? 'Go anyway' : 'No-go' }}</button>
      </template>
    </Modal>
  </section>
</template>

<style scoped>
.status,
.gate,
.pair {
  display: grid;
  gap: 6px;
}
.status {
  padding-bottom: 8px;
  border-bottom: 1px solid var(--border);
}
.figures {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 12px;
  font-size: 12.5px;
}
.note {
  display: flex;
  gap: 6px;
  align-items: flex-start;
  margin: 0;
  font-size: 12px;
  line-height: 1.4;
}
.note :deep(svg),
.board :deep(svg) {
  width: 14px;
  height: 14px;
  flex: none;
  margin-top: 1px;
}
.board {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 3px;
  font-size: 12px;
}
.board li {
  display: flex;
  gap: 6px;
  align-items: flex-start;
}
.board .mono {
  margin-left: auto;
  text-align: right;
}
.row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}
.small {
  font-size: 11.5px;
}
.good {
  color: var(--success);
}
.bad {
  color: var(--danger);
}
</style>
