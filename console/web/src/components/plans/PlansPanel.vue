<script setup lang="ts">
// The Plans panel beside the Visualize views: the live approach with its go/no-go and abort,
// and the prediction the views draw. Planning itself is on the run's planner page.
import { Route, X } from 'lucide-vue-next'
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import FlightStatus from '@/components/planner/FlightStatus.vue'
import SelectBox from '@/components/ui/SelectBox.vue'
import type { ApproachWatch } from '@/composables/useApproach'
import type { Predictions } from '@/composables/usePredictions'
import { verdicts } from '@/globe/planner'
import ApproachStatus from './ApproachStatus.vue'

const props = defineProps<{
  plans: Predictions
  /** The live run's standing, holds and abort. */
  approach: ApproachWatch
  runId: string
  /** Whether the viewer may act on the run now: an instructor on a flying run. */
  canAct: boolean
}>()
defineEmits<{ close: [] }>()

const { predictions, shown, stepping, choices, choice, error } = props.plans
const headlines = computed(() => (shown.value?.summary ? verdicts(shown.value.summary) : []))
const planner = computed(() => ({
  path: `/runs/${encodeURIComponent(props.runId)}/plan`,
  query: shown.value ? { plan: shown.value.id } : {},
}))
</script>

<template>
  <aside class="plans" aria-label="Plans">
    <header>
      <span class="panel-title">Plans</span>
      <button class="btn btn-ghost btn-icon btn-sm" aria-label="Close the plans panel" title="Close" @click="$emit('close')">
        <X />
      </button>
    </header>
    <ApproachStatus :approach="approach" :can-act="canAct" />
    <RouterLink :to="planner" class="btn btn-primary"><Route />Open the planner</RouterLink>
    <p v-if="!predictions.length" class="hint faint">
      Predict the run ahead and plan routes and burns there; what they do is drawn here.
    </p>
    <label v-else class="toggle">
      <span>Draw</span>
      <SelectBox v-model="choice" :options="choices" aria-label="Prediction drawn" />
    </label>
    <p v-if="error" class="hint error-text">{{ error }}</p>
    <p v-else-if="shown?.state === 'failed'" class="hint error-text">{{ shown.error || 'The prediction failed.' }}</p>
    <p v-else-if="shown?.state === 'running'" class="hint faint">It is being worked out…</p>
    <template v-if="shown?.summary">
      <label class="toggle">
        <span>Step through it</span>
        <button class="switch" role="switch" :aria-checked="stepping" aria-label="Step through the prediction" @click="stepping = !stepping" />
      </label>
      <p class="hint faint">
        {{ stepping ? 'The views show the predicted future; the run flies on.' : 'Dashed on the globe and in RIC 3D.' }}
      </p>
      <dl>
        <template v-for="v in headlines" :key="v.label">
          <dt>{{ v.label }}</dt>
          <dd :class="v.tone" :title="v.note">{{ v.value }}</dd>
        </template>
      </dl>
      <FlightStatus :plans="plans" :can-act="canAct" />
    </template>
  </aside>
</template>

<style scoped>
.plans {
  overflow: auto;
  padding: var(--space-3);
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
}
header,
.toggle {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-3);
}
.toggle {
  font-size: 12.5px;
}
.hint {
  margin: 0;
  font-size: 12px;
  line-height: 1.45;
}
dl {
  display: grid;
  grid-template-columns: 1fr auto;
  gap: 4px 12px;
  margin: 0;
  font-size: 12.5px;
}
dt {
  color: var(--text-muted);
}
dd {
  margin: 0;
  text-align: right;
}
.good {
  color: var(--success);
}
.warn {
  color: var(--warning);
}
.bad,
.error-text {
  color: var(--danger);
}
</style>
