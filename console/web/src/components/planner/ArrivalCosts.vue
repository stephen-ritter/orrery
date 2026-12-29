<script setup lang="ts">
// What reaching each waypoint at other times would cost, and which of them keep the rules.
import { computed, ref } from 'vue'
import type { RouteOption, RouteResult } from '@/api/types'
import { useSize } from '@/composables/useSize'
import { niceTicks } from '@/globe/relative'
import { timeTicks } from '@/globe/planner'
import { goalText } from '@/globe/route'
import { formatElapsed } from '@/globe/time'

const props = defineProps<{ route: RouteResult }>()
const host = ref<HTMLElement | null>(null)
const size = useSize(host, 800, 400)
const LEFT = 64
const HEIGHT = 170

const plots = computed(() =>
  props.route.options.flatMap((options, n) => {
    if (options.length < 3) return []
    const taken = props.route.goals[n].arrive_t
    const cost = options.find((o) => Math.abs(o.t - taken) < 1)?.dv_mps ?? 0
    // Up to three times the cheapest, or the one taken, so the choices near them can be told apart.
    const top = Math.max(3 * Math.min(...options.map((o) => o.dv_mps)), 1.15 * cost)
    const [t0, t1] = [options[0].t, options[options.length - 1].t]
    const wide = Math.max(size.value.width - LEFT - 20, 50)
    const x = (t: number) => LEFT + ((t - t0) / Math.max(t1 - t0, 1)) * wide
    const y = (dv: number) => 14 + (1 - dv / top) * (HEIGHT - 40)
    return [
      {
        n,
        goal: props.route.goals[n],
        dots: options.filter((o) => o.dv_mps <= top).map((o) => ({ o, x: x(o.t), y: y(o.dv_mps) })),
        taken: x(taken),
        ticks: niceTicks(0, top, 3).map((v) => ({ v, y: y(v) })),
        times: timeTicks(t0, t1, wide / 90).map((t) => ({ t, x: x(t) })),
        right: LEFT + wide,
      },
    ]
  }),
)
const over = ref<{ n: number; o: RouteOption } | null>(null)
function describe(o: RouteOption): string {
  const safe = !o.kept ? 'breaks a rule' : o.clear ? 'keeps the rules' : 'keeps the rules, not clear if thrust stops'
  return `${formatElapsed(o.t)}: ${o.dv_mps.toFixed(3)} m/s, ${safe}`
}
</script>

<template>
  <div ref="host" class="costs">
    <p v-if="!plots.length" class="faint">
      The arrival times of this route were all set, or its goals are not waypoints. Leave “Arrive at” empty to compare times.
    </p>
    <template v-else>
      <ul class="key">
        <li><i class="dot" />Keeps the rules</li>
        <li><i class="dot unclear" />Keeps them, not clear if thrust stops</li>
        <li><i class="dot broken" />Breaks a rule</li>
        <li><i class="line" />Arrival taken</li>
      </ul>
      <figure v-for="p in plots" :key="p.n" @mouseleave="over = null">
        <figcaption>
          <span>Goal {{ p.n + 1 }}, {{ goalText(p.goal) }}: Δv by arrival time</span>
          <strong v-if="over?.n === p.n">{{ describe(over.o) }}</strong>
        </figcaption>
        <svg :width="size.width" :height="HEIGHT" role="img" :aria-label="`Δv to goal ${p.n + 1} by arrival time`">
          <g v-for="t in p.ticks" :key="t.v">
            <line :x1="LEFT" :x2="p.right" :y1="t.y" :y2="t.y" class="grid" />
            <text :x="LEFT - 8" :y="t.y + 4" text-anchor="end">{{ t.v.toFixed(2) }} m/s</text>
          </g>
          <text v-for="t in p.times" :key="t.t" :x="t.x" :y="HEIGHT - 6" text-anchor="middle">{{ formatElapsed(t.t) }}</text>
          <line :x1="p.taken" :x2="p.taken" y1="6" :y2="HEIGHT - 26" class="taken" />
          <g v-for="d in p.dots" :key="d.o.t" @mouseenter="over = { n: p.n, o: d.o }">
            <circle :cx="d.x" :cy="d.y" r="12" fill="transparent" />
            <circle
              :cx="d.x"
              :cy="d.y"
              :r="over?.n === p.n && over.o === d.o ? 6 : 4.5"
              class="mark"
              :class="{ broken: !d.o.kept, unclear: d.o.kept && !d.o.clear }"
            />
          </g>
        </svg>
      </figure>
    </template>
  </div>
</template>

<style scoped>
.costs {
  height: 100%;
  overflow: auto;
}
.key {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 16px;
  margin: 0 0 12px;
  padding: 0;
  list-style: none;
  font-size: 12px;
  color: var(--text-muted);
}
.key li {
  display: flex;
  align-items: center;
  gap: 6px;
}
.dot {
  width: 9px;
  height: 9px;
  border-radius: 50%;
  background: var(--accent);
}
.dot.unclear {
  background: var(--warning);
}
.dot.broken {
  background: none;
  border: 1.5px solid var(--danger);
}
.line {
  width: 1.5px;
  height: 14px;
  background: var(--text-muted);
}
figure {
  margin: 0 0 16px;
}
figcaption {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 4px 12px;
  font-size: 12.5px;
  color: var(--text-muted);
}
figcaption strong {
  color: var(--text);
}
svg {
  display: block;
}
text {
  fill: var(--text-faint);
  font-size: 11px;
}
.grid {
  stroke: var(--border);
}
.taken {
  stroke: var(--text-muted);
  stroke-width: 1.5;
}
.mark {
  fill: var(--accent);
  stroke: var(--surface);
  stroke-width: 1.5;
  pointer-events: none;
}
.mark.unclear {
  fill: var(--warning);
}
.mark.broken {
  fill: none;
  stroke: var(--danger);
}
</style>
