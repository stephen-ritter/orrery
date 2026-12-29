<script setup lang="ts">
// One quantity of a prediction against run time, with what the run has flown over it, a limit
// and the burns. Every chart and the timeline under them share the time pointed at.
import { computed, ref } from 'vue'
import { useSize } from '@/composables/useSize'
import { niceTicks } from '@/globe/relative'
import { timeTicks, valueNear, type Sample } from '@/globe/planner'
import { formatElapsed } from '@/globe/time'
import { GUTTER_LEFT, GUTTER_RIGHT } from './layout'

const props = withDefaults(
  defineProps<{
    title: string
    series: Sample[]
    flown?: Sample[]
    /** Allowed values, as stretches of steps. */
    limit?: Sample[][]
    limitName?: string
    from: number
    until: number
    format: (v: number) => string
    now?: number | null
    burns?: number[]
    /** Whether zero is always on the axis. */
    zero?: boolean
    /** Whether the time axis is labelled under this chart. */
    axis?: boolean
  }>(),
  { flown: () => [], limit: () => [], limitName: 'limit', now: null, burns: () => [], zero: true, axis: false },
)
const at = defineModel<number | null>('at', { required: true })

const host = ref<HTMLElement | null>(null)
const size = useSize(host, 800, 120)
const foot = computed(() => (props.axis ? 20 : 6))
const reach = computed(() => {
  const values = [...props.series, ...props.flown, ...props.limit.flat()].map((s) => s.v)
  if (!values.length) return { lo: 0, hi: 1 }
  let lo = values.reduce((a, v) => Math.min(a, v), props.zero ? 0 : Infinity)
  let hi = values.reduce((a, v) => Math.max(a, v), props.zero ? 0 : -Infinity)
  const room = (hi - lo || Math.abs(hi) || 1) * 0.08
  if (lo !== 0) lo -= room
  if (hi !== 0) hi += room
  return { lo, hi }
})
const wide = computed(() => Math.max(size.value.width - GUTTER_LEFT - GUTTER_RIGHT, 10))
const tall = computed(() => Math.max(size.value.height - 8 - foot.value, 10))
const x = (t: number) => GUTTER_LEFT + ((t - props.from) / Math.max(props.until - props.from, 1e-9)) * wide.value
const y = (v: number) => 8 + (1 - (v - reach.value.lo) / Math.max(reach.value.hi - reach.value.lo, 1e-12)) * tall.value
const line = (s: Sample[]) => s.map((p, k) => `${k ? 'L' : 'M'}${x(p.t).toFixed(1)} ${y(p.v).toFixed(1)}`).join('')
const ticks = computed(() => niceTicks(reach.value.lo, reach.value.hi, 4))
/** The labelled times; one too near the right edge to fit is left out. */
const times = computed(() => timeTicks(props.from, props.until, wide.value / 90).filter((t) => x(t) < size.value.width - 30))
const here = computed(() => {
  if (at.value === null) return null
  const v = valueNear(props.series, at.value)
  const flown = valueNear(props.flown, at.value)
  const limit = props.limit.map((s) => valueNear(s, at.value!)).find((l) => l !== null)
  return { t: at.value, v, flown, limit: limit ?? null }
})

function point(event: PointerEvent): void {
  const left = event.clientX - host.value!.getBoundingClientRect().left
  const t = props.from + ((left - GUTTER_LEFT) / wide.value) * (props.until - props.from)
  at.value = t >= props.from && t <= props.until ? t : null
}
</script>

<template>
  <figure>
    <figcaption>
      <span>{{ title }}</span>
      <span v-if="here && here.v !== null" class="value">
        <strong>{{ format(here.v) }}</strong>
        <template v-if="here.flown !== null"> · flown {{ format(here.flown) }}</template>
        <template v-if="here.limit !== null"> · {{ limitName }} {{ format(here.limit) }}</template>
        <span class="faint"> at {{ formatElapsed(here.t) }}</span>
      </span>
    </figcaption>
    <div ref="host" class="host" @pointermove="point" @pointerleave="at = null">
      <svg :width="size.width" :height="size.height" role="img" :aria-label="`${title} against run time`">
        <g v-for="v in ticks" :key="v">
          <line :x1="GUTTER_LEFT" :x2="GUTTER_LEFT + wide" :y1="y(v)" :y2="y(v)" class="grid" :class="{ zero: v === 0 }" />
          <text :x="GUTTER_LEFT - 8" :y="y(v) + 4" text-anchor="end">{{ format(v) }}</text>
        </g>
        <path v-for="(b, k) in burns" :key="`b${k}`" :d="`M${x(b)} ${8 + tall}v-${tall}`" class="burn" />
        <path v-for="(s, k) in limit" :key="`l${k}`" :d="line(s)" class="limit" />
        <path :d="line(series)" class="planned" />
        <path v-if="flown.length" :d="line(flown)" class="flown" />
        <line v-if="now !== null && now >= from && now <= until" :x1="x(now)" :x2="x(now)" y1="4" :y2="8 + tall" class="now" />
        <g v-if="here">
          <line :x1="x(here.t)" :x2="x(here.t)" y1="4" :y2="8 + tall" class="cross" />
          <circle v-if="here.v !== null" :cx="x(here.t)" :cy="y(here.v)" r="4" class="dot" />
        </g>
        <g v-if="axis">
          <text v-for="t in times" :key="t" :x="x(t)" :y="size.height - 4" text-anchor="middle">{{ formatElapsed(t) }}</text>
        </g>
      </svg>
    </div>
  </figure>
</template>

<style scoped>
figure {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  margin: 0;
}
figcaption {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  font-size: 12px;
  color: var(--text-muted);
}
.value strong {
  color: var(--text);
}
.host {
  position: relative;
  flex: 1;
  min-height: 0;
}
svg {
  position: absolute;
  inset: 0;
}
text {
  fill: var(--text-faint);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
}
.grid {
  stroke: var(--border);
}
.zero {
  stroke: var(--border-strong);
}
.planned,
.flown,
.limit {
  fill: none;
  stroke: var(--accent);
  stroke-width: 2;
  stroke-linejoin: round;
}
.flown {
  stroke: var(--warning);
}
.limit {
  stroke: var(--text-muted);
  stroke-width: 1.5;
  stroke-dasharray: 6 4;
}
.burn {
  stroke: var(--text-faint);
  stroke-opacity: 0.45;
}
.now {
  stroke: var(--warning);
  stroke-width: 1.5;
}
.cross {
  stroke: var(--text-muted);
}
.dot {
  fill: var(--accent-strong);
  stroke: var(--surface);
  stroke-width: 2;
}
</style>
