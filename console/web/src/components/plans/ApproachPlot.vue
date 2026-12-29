<script setup lang="ts">
// A predicted approach from the side, in the target's RIC frame: in-track across, radial up, at
// one scale, with the keep-out zone, the corridor, the waypoints and the live vehicle.
import { computed, ref, watch } from 'vue'
import { api } from '@/api/client'
import type { LiveSafety, Prediction } from '@/api/types'
import { decodePaths, type Path } from '@/globe/paths'
import { metres } from '@/globe/prediction'

const props = defineProps<{ runId: string; prediction: Prediction; craft: string[]; live: LiveSafety | null }>()

const W = 300
const H = 190
const which = ref(0)
const rules = computed(() => props.prediction.summary?.safety?.rules ?? [])
const pair = computed(() => rules.value[which.value] ?? null)
const path = ref<Path | null>(null)
/** Half the plot's width [m]; null fits the path. */
const zoom = ref<number | null>(null)

watch(
  [() => props.prediction.id, pair],
  async ([id, rule]) => {
    path.value = null
    const summary = props.prediction.summary
    if (!rule || !summary) return
    try {
      const values = await api.trackPath(api.predictionTrackBase(props.runId, id), {
        frame: 'ric',
        ref: props.craft.indexOf(rule.around),
        since: summary.from.t,
        until: summary.until,
        tol: 0.2,
      })
      if (id !== props.prediction.id || rule !== pair.value) return
      path.value = decodePaths(values, props.craft.length)[props.craft.indexOf(rule.spacecraft)] ?? null
    } catch {
      /* the views report a track that cannot be read */
    }
  },
  { immediate: true },
)

const points = computed(() => {
  const p = path.value
  return p ? Array.from(p.t, (_, i) => ({ r: p.p[3 * i], i: p.p[3 * i + 1] })) : []
})
const goals = computed(() =>
  (props.prediction.summary?.route?.goals ?? []).flatMap((g, n) =>
    g.kind === 'waypoint' && g.around === pair.value?.around ? [{ n: n + 1, r: g.position_m[0], i: g.position_m[1] }] : [],
  ),
)
const here = computed(() => {
  const p = props.live?.pairs.find((q) => q.spacecraft === pair.value?.spacecraft && q.around === pair.value?.around)
  return p ? { r: p.ric_m[0], i: p.ric_m[1] } : null
})
/** Metres per unit, and the in-track place at the middle. */
const view = computed(() => {
  const zone = pair.value?.zone_m ?? pair.value?.approach?.contact_m ?? 0
  if (zoom.value) return { scale: zoom.value / (W / 2 - 10), mid: 0 }
  const across = [...points.value.map((p) => p.i), -zone, zone]
  const up = Math.max(zone, ...points.value.map((p) => Math.abs(p.r)))
  const [a, b] = [Math.min(...across), Math.max(...across)]
  return { scale: Math.max((b - a) / (W - 24), up / (H / 2 - 12), 1e-3), mid: (a + b) / 2 }
})
const x = (i: number) => W / 2 + (i - view.value.mid) / view.value.scale
const y = (r: number) => H / 2 - r / view.value.scale
const line = computed(() => points.value.map((p, k) => `${k ? 'L' : 'M'}${x(p.i).toFixed(1)} ${y(p.r).toFixed(1)}`).join(''))
/** The corridor's side view; none for one in the target's body frame or across the plot. */
const cone = computed(() => {
  const a = pair.value?.approach
  if (!a || a.frame !== 'ric') return null
  const size = Math.hypot(...a.axis)
  const [r, i] = [a.axis[0] / size, a.axis[1] / size]
  if (Math.hypot(r, i) < 0.99) return null
  const far = a.length_m * Math.cos((a.half_angle_deg * Math.PI) / 180)
  const half = a.radius_m + far * Math.tan((a.half_angle_deg * Math.PI) / 180)
  const at = (along: number, off: number) => `${x(i * along + r * off).toFixed(1)} ${y(r * along - i * off).toFixed(1)}`
  return `M${at(0, a.radius_m)}L${at(far, half)}L${at(far, -half)}L${at(0, -a.radius_m)}Z`
})
const bar = computed(() => {
  const near = (view.value.scale * W) / 4
  const step = 10 ** Math.floor(Math.log10(near))
  return [5, 2, 1].map((k) => k * step).find((v) => v <= near) ?? step
})
const zooms = computed(() => {
  const near = pair.value?.zone_m ?? (pair.value?.approach?.contact_m ?? 50) * 5
  return [
    { value: null, label: 'All' },
    { value: near * 2.5, label: 'Near' },
    { value: near * 0.6, label: 'Close' },
  ]
})
</script>

<template>
  <figure v-if="pair">
    <figcaption>
      <select v-if="rules.length > 1" v-model="which" aria-label="Approach shown">
        <option v-for="(p, n) in rules" :key="n" :value="n">{{ p.spacecraft }} to {{ p.around }}</option>
      </select>
      <span v-else>{{ pair.spacecraft }} to {{ pair.around }}, from the side</span>
      <span class="zoom">
        <button
          v-for="z in zooms"
          :key="z.label"
          class="btn btn-ghost btn-sm"
          :class="{ active: zoom === z.value }"
          :aria-pressed="zoom === z.value"
          @click="zoom = z.value"
        >
          {{ z.label }}
        </button>
      </span>
    </figcaption>
    <svg :viewBox="`0 0 ${W} ${H}`" role="img" :aria-label="`${pair.spacecraft}'s predicted path about ${pair.around}`">
      <circle v-if="pair.zone_m" :cx="x(0)" :cy="y(0)" :r="pair.zone_m / view.scale" class="zone" />
      <path v-if="cone" :d="cone" class="corridor" />
      <line x1="0" :x2="W" :y1="y(0)" :y2="y(0)" class="axis" />
      <circle v-if="pair.approach" :cx="x(0)" :cy="y(0)" :r="Math.max(pair.approach.contact_m / view.scale, 1.5)" class="contact" />
      <path v-if="line" :d="line" class="path" />
      <g v-for="g in goals" :key="g.n">
        <circle :cx="x(g.i)" :cy="y(g.r)" r="3.5" class="goal" />
        <text :x="x(g.i)" :y="y(g.r) - 7" text-anchor="middle">{{ g.n }}</text>
      </g>
      <path v-if="here" :d="`M${x(here.i) - 5} ${y(here.r)}l5 -5l5 5l-5 5z`" class="live" />
      <line x1="8" :x2="8 + bar / view.scale" :y1="H - 8" :y2="H - 8" class="bar" />
      <text x="8" :y="H - 13">{{ metres(bar) }}</text>
      <text :x="W - 4" :y="H - 6" text-anchor="end">target's motion →</text>
    </svg>
    <p class="key faint">
      Shaded: keep-out zone, with the corridor through it. Numbers: goals.<template v-if="here"> Diamond: the live vehicle.</template>
    </p>
  </figure>
</template>

<style scoped>
figure {
  margin: 0;
}
figcaption {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 11.5px;
}
.active {
  color: var(--accent);
}
select {
  font-size: 11.5px;
  color: inherit;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 4px;
}
svg {
  display: block;
  width: 100%;
}
.zone {
  fill: var(--danger-soft);
  stroke: var(--danger);
  stroke-opacity: 0.5;
}
.corridor {
  fill: var(--success-soft);
  stroke: var(--success);
  stroke-opacity: 0.6;
}
.contact {
  fill: var(--danger);
  fill-opacity: 0.6;
}
.axis {
  stroke: var(--border-strong);
}
.path {
  fill: none;
  stroke: var(--accent);
  stroke-width: 1.5;
}
.goal {
  fill: var(--surface);
  stroke: var(--text);
  stroke-width: 1.5;
}
.live {
  fill: var(--warning);
  stroke: var(--surface);
}
.bar {
  stroke: var(--text-muted);
  stroke-width: 2;
}
text {
  fill: var(--text-muted);
  font-size: 10px;
}
.key {
  margin: 0;
  font-size: 11.5px;
}
</style>
