<script setup lang="ts">
// The route being written: where a spacecraft is to be, in order. The world works the burns out.
import { LoaderCircle, X } from 'lucide-vue-next'
import { computed } from 'vue'
import SelectBox from '@/components/ui/SelectBox.vue'
import { METHODS, type Predictions } from '@/composables/usePredictions'
import { CORRECTIONS, GOALS, MAX_GOALS } from '@/globe/route'

const props = defineProps<{ plans: Predictions; craft: string[]; beforeLaunch?: boolean }>()
const { route, routeFrom, addGoal, routeProblem, predictRoute, busy } = props.plans

const names = computed(() => props.craft.map((n) => ({ value: n, label: n })))
const others = computed(() => names.value.filter((n) => n.value !== route.value?.spacecraft))

function cancel(): void {
  route.value = null
}
function remove(i: number): void {
  route.value?.goals.splice(i, 1)
}
</script>

<template>
  <section v-if="route" class="route" aria-label="Route">
    <div class="panel-title">Route from {{ routeFrom ? `${routeFrom}'s snapshot` : beforeLaunch ? 'the scenario\'s start' : 'the run now' }}</div>
    <div class="row">
      <SelectBox v-model="route.spacecraft" :options="names" aria-label="Spacecraft that flies the route" />
      <SelectBox v-model="route.method" :options="METHODS" aria-label="How the burns are flown" />
    </div>
    <label class="line">
      <span>First burn at</span>
      <input v-model="route.depart" class="field mono" aria-label="First burn, run time" title="Run time, as T+m:ss or h:mm:ss" />
    </label>

    <div v-for="(g, i) in route.goals" :key="i" class="goal">
      <div class="row">
        <span class="count">{{ i + 1 }}</span>
        <SelectBox v-model="g.kind" :options="GOALS" :aria-label="`Goal ${i + 1} kind`" />
        <SelectBox
          v-if="g.kind === 'waypoint' || g.kind === 'phase'"
          v-model="g.around"
          :options="others"
          :aria-label="`Goal ${i + 1} is relative to`"
        />
        <button class="btn btn-ghost btn-icon btn-sm" :aria-label="`Remove goal ${i + 1}`" title="Remove" @click="remove(i)">
          <X />
        </button>
      </div>
      <template v-if="g.kind === 'waypoint'">
        <div class="row" title="R is up, I is along the target's motion (− is behind it), C is across">
          <label v-for="(axis, j) in ['R', 'I', 'C']" :key="axis" class="axis">
            <span class="faint">{{ axis }}</span>
            <input v-model.number="g.position[j]" class="field mono" type="number" step="10" :aria-label="`Goal ${i + 1} ${axis}, metres`" />
          </label>
          <span class="faint">m</span>
        </div>
        <label class="line">
          <span>Arrive at</span>
          <input
            v-model="g.at"
            class="field mono"
            placeholder="best time"
            :aria-label="`Goal ${i + 1} arrival, run time`"
            title="Empty: the cheapest time that keeps the approach rules"
          />
        </label>
      </template>
      <div v-else-if="g.kind === 'phase'" class="row">
        <input v-model.number="g.inTrackKm" class="field mono" type="number" step="1" :aria-label="`Goal ${i + 1} distance along the orbit, km`" />
        <span class="faint">km ahead (− behind), in</span>
        <input v-model.number="g.revs" class="field mono few" type="number" min="1" step="1" :aria-label="`Goal ${i + 1} orbits`" />
        <span class="faint">orbits</span>
      </div>
      <label v-else-if="g.kind === 'altitude'" class="line">
        <span>Circular orbit at</span>
        <input v-model.number="g.altitudeKm" class="field mono" type="number" step="10" :aria-label="`Goal ${i + 1} altitude, km`" />
        <span class="faint">km</span>
      </label>
      <label v-else class="line">
        <span>Tilt to the equator</span>
        <input v-model.number="g.inclinationDeg" class="field mono" type="number" step="0.1" :aria-label="`Goal ${i + 1} inclination, degrees`" />
        <span class="faint">°</span>
      </label>
      <SelectBox
        v-if="g.kind === 'waypoint' || g.kind === 'phase'"
        v-model="g.corrections"
        :options="CORRECTIONS"
        :aria-label="`Goal ${i + 1} corrections`"
        title="Small burns on the way, sized when they are due from what the ground knows then. They take out the errors of the burn before."
      />
      <div v-if="i < route.goals.length - 1" class="row">
        <label class="line">
          <span>Hold</span>
          <input v-model.number="g.holdMin" class="field mono few" type="number" min="0" step="1" :aria-label="`Goal ${i + 1} hold, minutes`" />
          <span class="faint">min</span>
        </label>
        <label class="line">
          <input v-model="g.gate" type="checkbox" />
          <span>wait for a go</span>
        </label>
      </div>
    </div>

    <p v-if="routeProblem" class="hint error-text">{{ routeProblem }}</p>
    <div class="row actions">
      <button class="btn btn-sm" :disabled="route.goals.length >= MAX_GOALS" @click="addGoal">Add goal</button>
      <button class="btn btn-sm btn-primary" :disabled="busy || !!routeProblem" @click="predictRoute">
        <LoaderCircle v-if="busy" class="spin" />
        Work out the burns
      </button>
      <button class="btn btn-ghost btn-sm" @click="cancel">Cancel</button>
    </div>
    <p class="hint faint">
      R is up, I is along the target's motion (− is behind it), C is across. The burns are corrected on copies of the run
      until every goal is met. A live burn does not turn the vehicle first, so “Point, then burn” is for analysis.
    </p>
  </section>
</template>

<style scoped>
.route,
.goal {
  display: grid;
  gap: 6px;
}
.goal {
  padding-top: 10px;
  margin-top: 4px;
  border-top: 1px solid var(--border);
}
.row,
.line,
.axis {
  display: flex;
  gap: 6px;
  align-items: center;
  font-size: 12px;
}
.row :deep(select) {
  flex: 1;
  width: auto;
}
.count {
  display: grid;
  flex: none;
  place-items: center;
  width: 22px;
  height: 22px;
  font-size: 12px;
  font-weight: 600;
  border: 1.5px dashed var(--accent-strong);
  border-radius: 50%;
}
.actions {
  flex-wrap: wrap;
}
.line > span:first-child {
  white-space: nowrap;
}
.axis {
  flex: 1;
  min-width: 0;
}
.field {
  min-width: 0;
  width: 100%;
  flex: 1;
  height: 32px;
  padding: 3px 8px;
  font-size: 13px;
  background: transparent;
  color: inherit;
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-sm);
}
.few {
  flex: 0 0 52px;
}
.hint {
  margin: 0;
  font-size: 12px;
  line-height: 1.45;
}
.error-text {
  color: var(--danger);
}
</style>
