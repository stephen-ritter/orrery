<script setup lang="ts">
// Where each copy of a spread puts one spacecraft relative to another, against the prediction,
// at the prediction's closest approach. In-track is across and radial is up, at one scale.
import { computed, ref } from 'vue'
import { useSize } from '@/composables/useSize'
import { metres } from '@/globe/prediction'

const props = defineProps<{ misses: [number, number, number][]; who: string }>()

const host = ref<HTMLElement | null>(null)
const size = useSize(host, 500, 260)
const reach = computed(() => {
  const x = Math.max(...props.misses.map((m) => Math.abs(m[1])), 1e-3)
  const y = Math.max(...props.misses.map((m) => Math.abs(m[0])), 1e-3)
  return Math.max(x / (size.value.width / 2 - 14), y / (size.value.height / 2 - 18))
})
/** A round length near a quarter of the plot, for the scale bar. */
const bar = computed(() => {
  const near = (reach.value * size.value.width) / 4
  const step = 10 ** Math.floor(Math.log10(near))
  return [5, 2, 1].map((k) => k * step).find((v) => v <= near) ?? step
})
const dots = computed(() =>
  props.misses.map((m) => ({ x: size.value.width / 2 + m[1] / reach.value, y: size.value.height / 2 - m[0] / reach.value, miss: m })),
)
const over = ref<number | null>(null)
const readout = computed(() => {
  const m = over.value === null ? null : props.misses[over.value]
  return m ? `copy ${over.value! + 1}: R ${metres(m[0])}, I ${metres(m[1])}, C ${metres(m[2])}` : 'Each dot is one copy; the cross is the prediction.'
})
</script>

<template>
  <div class="plot">
    <div ref="host" class="host">
    <svg :width="size.width" :height="size.height" role="img" :aria-label="`${who}: ${misses.length} copies about the prediction`" @mouseleave="over = null">
      <line :x1="0" :x2="size.width" :y1="size.height / 2" :y2="size.height / 2" class="axis" />
      <line :x1="size.width / 2" :x2="size.width / 2" :y1="0" :y2="size.height" class="axis" />
      <g v-for="(d, i) in dots" :key="i" @mouseenter="over = i">
        <circle :cx="d.x" :cy="d.y" r="9" fill="transparent" />
        <circle :cx="d.x" :cy="d.y" :r="over === i ? 5 : 4" class="dot" />
      </g>
      <path :d="`M${size.width / 2 - 6} ${size.height / 2}h12M${size.width / 2} ${size.height / 2 - 6}v12`" class="plan" />
      <text :x="size.width - 4" :y="size.height / 2 - 5" text-anchor="end">in-track</text>
      <text :x="size.width / 2 + 5" y="11">radial</text>
      <line :x1="8" :x2="8 + bar / reach" :y1="size.height - 8" :y2="size.height - 8" class="bar" />
      <text x="8" :y="size.height - 13">{{ metres(bar) }}</text>
    </svg>
    </div>
    <div class="read faint">{{ readout }}</div>
  </div>
</template>

<style scoped>
.plot {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-height: 0;
}
.host {
  position: relative;
  flex: 1;
  min-height: 200px;
  border-radius: var(--radius-sm);
  background: var(--bg);
}
svg {
  position: absolute;
  inset: 0;
}
.axis {
  stroke: var(--border);
}
.dot {
  fill: var(--accent);
  fill-opacity: 0.75;
  stroke: var(--surface);
  stroke-width: 1;
  pointer-events: none;
}
.plan {
  stroke: var(--text);
  stroke-width: 2;
  pointer-events: none;
}
.bar {
  stroke: var(--text-muted);
  stroke-width: 2;
}
text {
  fill: var(--text-muted);
  font-size: 11px;
}
.read {
  font-size: 11.5px;
}
</style>
