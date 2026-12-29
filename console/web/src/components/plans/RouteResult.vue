<script setup lang="ts">
// What a plan's copy made of its route and the approach rules, and what arriving at other
// times would cost.
import { computed, ref } from 'vue'
import type { PredictionSummary, RouteOption } from '@/api/types'
import { correctionLines, driftLines, navigationLines, reachedLine, violationLines } from '@/globe/route'
import { formatElapsed } from '@/globe/time'

const props = defineProps<{ summary: PredictionSummary }>()

const broken = computed(() => (props.summary.safety ? violationLines(props.summary.safety) : []))
const adrift = computed(() => (props.summary.safety ? driftLines(props.summary.safety) : []))
const corrections = computed(() => (props.summary.route ? correctionLines(props.summary.route) : []))
const coarse = computed(() => (props.summary.route ? navigationLines(props.summary.route) : []))

const W = 300
const H = 90
/** Each waypoint's arrival times as a plot, up to three times the cheapest Δv or the one taken. */
const plots = computed(() =>
  (props.summary.route?.options ?? []).flatMap((options, n) => {
    if (options.length < 3) return []
    const taken = props.summary.route!.goals[n].arrive_t
    const cost = options.find((o) => Math.abs(o.t - taken) < 1)?.dv_mps ?? 0
    const top = Math.max(3 * Math.min(...options.map((o) => o.dv_mps)), 1.1 * cost)
    const [t0, t1] = [options[0].t, options[options.length - 1].t]
    const x = (t: number) => 6 + ((t - t0) / Math.max(t1 - t0, 1)) * (W - 12)
    const y = (dv: number) => H - 14 - (Math.min(dv, top) / top) * (H - 28)
    const dots = options.filter((o) => o.dv_mps <= top).map((o) => ({ o, x: x(o.t), y: y(o.dv_mps) }))
    return [{ n, dots, taken: x(taken), from: t0, until: t1 }]
  }),
)
const over = ref<{ n: number; o: RouteOption } | null>(null)

function describe(o: RouteOption): string {
  const safe = !o.kept ? 'breaks a rule' : o.clear ? 'keeps the rules' : 'keeps the rules, not clear if thrust stops'
  return `${formatElapsed(o.t)}: ${o.dv_mps.toFixed(2)} m/s, ${safe}`
}
</script>

<template>
  <section class="result">
    <template v-if="summary.route">
      <div class="panel-title">Goals</div>
      <ul class="list">
        <li v-for="(g, i) in summary.route.goals" :key="i" :class="{ 'error-text': !g.met }">
          <span class="mono faint">{{ i + 1 }}</span> {{ reachedLine(g) }}
        </li>
      </ul>
      <p v-if="!summary.route.met" class="hint error-text">
        Not every goal is met: a miss is over its tolerance, or a burn ended early.
      </p>
      <template v-if="coarse.length">
        <p class="hint warn">The copy flies as if the ground were exactly right. From its errors alone:</p>
        <ul class="list">
          <li v-for="line in coarse" :key="line" class="warn">{{ line }}</li>
        </ul>
      </template>
      <template v-if="corrections.length">
        <p class="hint">Corrections, each sized when it is due and flown only if it is needed:</p>
        <ul class="list">
          <li v-for="line in corrections" :key="line">{{ line }}</li>
        </ul>
      </template>
      <figure v-for="p in plots" :key="p.n">
        <figcaption class="hint">Goal {{ p.n + 1 }}: Δv by arrival time</figcaption>
        <svg :viewBox="`0 0 ${W} ${H}`" role="img" :aria-label="`Δv to goal ${p.n + 1} by arrival time`" @mouseleave="over = null">
          <line x1="6" :x2="W - 6" :y1="H - 14" :y2="H - 14" class="axis" />
          <line :x1="p.taken" :x2="p.taken" y1="4" :y2="H - 14" class="taken" />
          <g v-for="d in p.dots" :key="d.o.t" @mouseenter="over = { n: p.n, o: d.o }">
            <circle :cx="d.x" :cy="d.y" r="8" fill="transparent" />
            <circle :cx="d.x" :cy="d.y" r="3" class="dot" :class="{ broken: !d.o.kept, unclear: d.o.kept && !d.o.clear }" />
          </g>
          <text x="6" :y="H - 3">{{ formatElapsed(p.from) }}</text>
          <text :x="W - 6" :y="H - 3" text-anchor="end">{{ formatElapsed(p.until) }}</text>
        </svg>
        <p v-if="over?.n === p.n" class="hint faint">{{ describe(over.o) }}</p>
      </figure>
      <p v-if="plots.length" class="hint faint">
        Each line is the arrival taken. Hollow dots break a rule; amber ones are not clear if thrust stops.
      </p>
    </template>
    <template v-if="summary.safety">
      <div class="panel-title">Approach rules</div>
      <p v-if="!broken.length" class="hint">Every rule is kept.</p>
      <ul v-else class="list">
        <li v-for="line in broken" :key="line" class="error-text">{{ line }}</li>
      </ul>
      <p v-if="!adrift.length" class="hint">If thrust stops at any point, the drift stays clear.</p>
      <template v-else>
        <p class="hint warn">If thrust stops, the drift is not clear from:</p>
        <ul class="list">
          <li v-for="line in adrift" :key="line" class="warn">{{ line }}</li>
        </ul>
      </template>
    </template>
  </section>
</template>

<style scoped>
.result {
  display: grid;
  gap: 6px;
  padding-top: 6px;
  border-top: 1px solid var(--border);
}
.list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 4px;
  font-size: 12px;
}
.hint {
  margin: 0;
  font-size: 11.5px;
  line-height: 1.45;
}
.error-text {
  color: var(--danger);
}
.warn {
  color: var(--warning);
}
figure {
  margin: 0;
}
svg {
  display: block;
  width: 100%;
}
.axis {
  stroke: var(--border);
}
.taken {
  stroke: var(--text-muted);
  stroke-width: 1.5;
}
.dot {
  fill: var(--accent);
  pointer-events: none;
}
.dot.unclear {
  fill: var(--warning);
}
.dot.broken {
  fill: none;
  stroke: var(--danger);
  stroke-width: 1.5;
}
text {
  fill: var(--text-muted);
  font-size: 10px;
}
</style>
