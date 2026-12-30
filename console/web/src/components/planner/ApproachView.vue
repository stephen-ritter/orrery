<script setup lang="ts">
// One spacecraft's motion about another at one scale: from the side (in-track across, radial up)
// or from above (in-track across, cross-track up), with the rules, the goals and the live run.
// Scroll to zoom, drag to move; the point under the cursor is shared with the time charts.
import { computed, ref, watch } from 'vue'
import type { PairRules } from '@/api/types'
import { useSize } from '@/composables/useSize'
import { closingSeries, pointNear, rangeOf, valueNear, type Place, type RelPoint } from '@/globe/planner'
import { metres } from '@/globe/prediction'
import { formatElapsed } from '@/globe/time'

const props = defineProps<{
  pair: PairRules
  planned: RelPoint[]
  flown: RelPoint[]
  /** The plan's goals, and those of a route being written. */
  goals: Place[]
  draft: Place[]
  /** Run times burns start at. */
  burns: number[]
  live: RelPoint | null
  /** When `live` is, in words. */
  liveName?: string
}>()
/** The run time pointed at, here or on a chart. */
const at = defineModel<number | null>('at', { required: true })

const host = ref<HTMLElement | null>(null)
const size = useSize(host, 800, 420)
const side = ref<'side' | 'top'>('side')
/** Metres per pixel, and the place at the middle; null fits everything. */
const view = ref<{ scale: number; i: number; up: number } | null>(null)

type Point = Omit<RelPoint, 't'>
const upOf = (p: Point) => (side.value === 'side' ? p.r : p.c)
const zone = computed(() => props.pair.zone_m ?? 0)

/** The scale and middle that show `points` and the target, with room around them. */
function fit(points: Point[]): { scale: number; i: number; up: number } {
  const all: Point[] = [...points, { r: 0, i: 0, c: 0 }]
  const across = all.map((p) => p.i)
  const up = all.map(upOf)
  const [a, b, c, d] = [Math.min(...across), Math.max(...across), Math.min(...up), Math.max(...up)]
  const { width, height } = size.value
  return {
    scale: Math.max((b - a) / Math.max(width - 120, 50), (d - c) / Math.max(height - 110, 50), 1e-3),
    i: (a + b) / 2,
    up: (c + d) / 2,
  }
}
const fitted = computed(() => {
  const z = zone.value
  const edge = z ? [{ r: 0, i: -z, c: 0 }, { r: 0, i: z, c: 0 }] : []
  const here = props.live && !props.planned.length ? [props.live] : []
  return fit([...props.planned, ...here, ...props.goals, ...props.draft, ...edge])
})
const shown = computed(() => view.value ?? fitted.value)
watch([() => `${props.pair.spacecraft}|${props.pair.around}`, side], () => (view.value = null))

const x = (p: Point) => size.value.width / 2 + (p.i - shown.value.i) / shown.value.scale
const y = (p: Point) => size.value.height / 2 - (upOf(p) - shown.value.up) / shown.value.scale
const px = (m: number) => m / shown.value.scale
const O: Point = { r: 0, i: 0, c: 0 }
const line = (points: RelPoint[]) => points.map((p, k) => `${k ? 'L' : 'M'}${x(p).toFixed(1)} ${y(p).toFixed(1)}`).join('')
const plannedLine = computed(() => line(props.planned))
const flownLine = computed(() => line(props.flown))
const burnt = computed(() => props.burns.flatMap((t) => pointNear(props.planned, t) ?? []))

/** The corridor seen from this side; none for one in the target's body frame or across the view. */
const cone = computed(() => {
  const a = props.pair.approach
  if (!a || a.frame !== 'ric') return null
  const length = Math.hypot(...a.axis)
  const [i, up] = [a.axis[1] / length, (side.value === 'side' ? a.axis[0] : a.axis[2]) / length]
  if (Math.hypot(i, up) < 0.99) return null
  const half = (a.half_angle_deg * Math.PI) / 180
  const far = a.length_m * Math.cos(half)
  const wide = a.radius_m + far * Math.tan(half)
  const corner = (along: number, off: number) => {
    const u = up * along - i * off
    const p = { i: i * along + up * off, r: u, c: u }
    return `${x(p).toFixed(1)} ${y(p).toFixed(1)}`
  }
  return `M${corner(0, a.radius_m)}L${corner(far, wide)}L${corner(far, -wide)}L${corner(0, -a.radius_m)}Z`
})
const bar = computed(() => {
  const near = shown.value.scale * 140
  const step = 10 ** Math.floor(Math.log10(near))
  return [5, 2, 1].map((k) => k * step).find((v) => v <= near) ?? step
})
/** Round distances for the grid, about 90 pixels apart. */
const grid = computed(() => {
  const near = shown.value.scale * 90
  const step10 = 10 ** Math.floor(Math.log10(near))
  const step = [1, 2, 5, 10].map((k) => k * step10).find((v) => v >= near) ?? near
  const { width, height } = size.value
  const marks = (mid: number, half: number) => {
    const out: number[] = []
    for (let v = Math.ceil((mid - half) / step) * step; v <= mid + half; v += step) out.push(Math.abs(v) < step / 1e6 ? 0 : v)
    return out
  }
  return {
    across: marks(shown.value.i, (width / 2) * shown.value.scale),
    up: marks(shown.value.up, (height / 2) * shown.value.scale),
  }
})

const presets = computed(() => {
  const near = zone.value || (props.pair.approach?.contact_m ?? 20) * 5
  const about = (m: number) => ({ scale: (2 * m) / Math.min(size.value.width, size.value.height), i: 0, up: 0 })
  return [
    { label: 'Fit all', go: () => (view.value = null), on: !view.value },
    { label: zone.value ? 'Keep-out zone' : 'Near', go: () => (view.value = about(near * 1.3)), on: false },
    { label: 'Close in', go: () => (view.value = about(Math.max(near * 0.25, 5))), on: false },
  ]
})

function wheel(event: WheelEvent): void {
  const box = host.value!.getBoundingClientRect()
  const { scale, i, up } = shown.value
  const next = Math.min(Math.max(scale * Math.exp(event.deltaY * 0.0015), 1e-3), 1e5)
  const [dx, dy] = [event.clientX - box.left - size.value.width / 2, size.value.height / 2 - (event.clientY - box.top)]
  view.value = { scale: next, i: i + dx * (scale - next), up: up + dy * (scale - next) }
}
let grabbed: { x: number; y: number; i: number; up: number } | null = null
const dragging = ref(false)
function press(event: PointerEvent): void {
  grabbed = { x: event.clientX, y: event.clientY, i: shown.value.i, up: shown.value.up }
  ;(event.currentTarget as Element).setPointerCapture?.(event.pointerId)
}
function move(event: PointerEvent): void {
  if (grabbed) {
    const [dx, dy] = [event.clientX - grabbed.x, event.clientY - grabbed.y]
    if (Math.hypot(dx, dy) > 3) dragging.value = true
    if (dragging.value) {
      const scale = shown.value.scale
      view.value = { scale, i: grabbed.i - dx * scale, up: grabbed.up + dy * scale }
      return
    }
  }
  const box = host.value!.getBoundingClientRect()
  const [mx, my] = [event.clientX - box.left, event.clientY - box.top]
  let best: { t: number; d: number } | null = null
  for (let k = 1; k < props.planned.length; k++) {
    const [a, b] = [props.planned[k - 1], props.planned[k]]
    const [ax, ay, bx, by] = [x(a), y(a), x(b), y(b)]
    const size2 = (bx - ax) ** 2 + (by - ay) ** 2
    const f = size2 ? Math.min(Math.max(((mx - ax) * (bx - ax) + (my - ay) * (by - ay)) / size2, 0), 1) : 0
    const d = Math.hypot(ax + f * (bx - ax) - mx, ay + f * (by - ay) - my)
    if (!best || d < best.d) best = { t: a.t + f * (b.t - a.t), d }
  }
  at.value = best && best.d < 40 ? best.t : null
}
function release(): void {
  grabbed = null
  dragging.value = false
}
function leave(): void {
  if (!grabbed) at.value = null
}

const speeds = computed(() => closingSeries(props.planned))
const cursor = computed(() => (at.value === null ? null : pointNear(props.planned, at.value)))
const tip = computed(() => {
  const p = cursor.value
  if (!p) return null
  const speed = valueNear(speeds.value, p.t)
  const right = x(p) > size.value.width - 230
  return {
    p,
    range: metres(rangeOf(p)),
    speed: speed === null ? null : `${Math.abs(speed).toFixed(3)} m/s ${speed >= 0 ? 'closing' : 'opening'}`,
    style: {
      left: `${x(p) + (right ? -14 : 14)}px`,
      top: `${Math.min(Math.max(y(p) - 20, 6), size.value.height - 120)}px`,
      transform: right ? 'translateX(-100%)' : undefined,
    },
  }
})
</script>

<template>
  <div class="approach">
    <div class="bar-row">
      <slot />
      <div class="tabs" role="radiogroup" aria-label="Seen from">
        <button role="radio" :aria-checked="side === 'side'" @click="side = 'side'">Side</button>
        <button role="radio" :aria-checked="side === 'top'" @click="side = 'top'">Above</button>
      </div>
      <div class="presets">
        <button v-for="p in presets" :key="p.label" class="btn btn-ghost btn-sm" :aria-pressed="p.on" @click="p.go">{{ p.label }}</button>
      </div>
      <ul class="key" aria-label="Key">
        <li><i class="k-line planned" />Plan</li>
        <li v-if="flown.length"><i class="k-line flown" />Flown</li>
        <li v-if="burns.length"><i class="k-burn" />Burn</li>
        <li v-if="pair.zone_m"><i class="k-area zone" />Keep-out zone</li>
        <li v-if="cone"><i class="k-area corridor" />Corridor</li>
      </ul>
    </div>
    <div ref="host" class="host" :class="{ dragging }">
      <svg
        :width="size.width"
        :height="size.height"
        role="img"
        :aria-label="`${pair.spacecraft}'s path about ${pair.around}, seen from ${side === 'side' ? 'the side' : 'above'}`"
        @wheel.prevent="wheel"
        @pointerdown="press"
        @pointermove="move"
        @pointerup="release"
        @pointercancel="release"
        @pointerleave="leave"
      >
        <g class="grid">
          <line v-for="v in grid.across" :key="`a${v}`" :x1="x({ ...O, i: v })" :x2="x({ ...O, i: v })" y1="0" :y2="size.height" :class="{ zero: v === 0 }" />
          <line v-for="v in grid.up" :key="`u${v}`" x1="0" :x2="size.width" :y1="y({ ...O, r: v, c: v })" :y2="y({ ...O, r: v, c: v })" :class="{ zero: v === 0 }" />
        </g>
        <circle v-if="pair.zone_m" :cx="x(O)" :cy="y(O)" :r="px(pair.zone_m)" class="zone" />
        <path v-if="cone" :d="cone" class="corridor" />
        <path v-if="plannedLine" :d="plannedLine" class="planned" />
        <path v-if="flownLine" :d="flownLine" class="flown" />
        <circle v-if="pair.approach && px(pair.approach.contact_m) > 5" :cx="x(O)" :cy="y(O)" :r="px(pair.approach.contact_m)" class="contact" />
        <rect :x="x(O) - 5" :y="y(O) - 5" width="10" height="10" rx="2" class="target" />
        <text :x="x(O)" :y="y(O) + 20" text-anchor="middle" class="name">{{ pair.around }}</text>
        <path v-for="(b, k) in burnt" :key="`b${k}`" :d="`M${x(b)} ${y(b) - 6}l5.5 9.5h-11z`" class="burn" />
        <g v-for="g in goals" :key="`g${g.n}`">
          <circle :cx="x(g)" :cy="y(g)" r="10" class="goal" />
          <text :x="x(g)" :y="y(g) + 4" text-anchor="middle" class="num">{{ g.n }}</text>
        </g>
        <g v-for="g in draft" :key="`d${g.n}`">
          <circle :cx="x(g)" :cy="y(g)" r="10" class="goal draft" />
          <text :x="x(g)" :y="y(g) + 4" text-anchor="middle" class="num">{{ g.n }}</text>
        </g>
        <g v-if="live">
          <path :d="`M${x(live) - 8} ${y(live)}l8 -8l8 8l-8 8z`" class="live" />
          <text :x="x(live) + 12" :y="y(live) - 8" class="name">{{ pair.spacecraft }} {{ liveName ?? 'now' }}</text>
        </g>
        <circle v-if="cursor" :cx="x(cursor)" :cy="y(cursor)" r="5" class="cursor" />
        <g class="ticks">
          <text v-for="v in grid.across" :key="`ta${v}`" :x="x({ ...O, i: v })" :y="size.height - 24" text-anchor="middle">{{ v ? metres(v) : '0' }}</text>
        </g>
        <line :x1="size.width - 16 - px(bar)" :x2="size.width - 16" y1="16" y2="16" class="bar" />
        <text :x="size.width - 16" y="32" text-anchor="end">{{ metres(bar) }}</text>
        <text x="10" y="18">{{ side === 'side' ? '↑ up, away from the planet' : '↑ along the orbit normal' }}</text>
        <text :x="size.width - 10" :y="size.height - 8" text-anchor="end">{{ pair.around }}’s direction of motion →</text>
      </svg>
      <div v-if="tip" class="tip glass" role="status" :style="tip.style">
        <strong>{{ formatElapsed(tip.p.t) }}</strong>
        <span>{{ tip.range }} from {{ pair.around }}</span>
        <span v-if="tip.speed">{{ tip.speed }}</span>
        <span class="faint mono">R {{ metres(tip.p.r) }}, I {{ metres(tip.p.i) }}, C {{ metres(tip.p.c) }}</span>
      </div>
    </div>
  </div>
</template>

<style scoped>
.approach {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
}
.bar-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 10px;
  padding: 0 0 8px;
}
.presets {
  display: flex;
}
.presets [aria-pressed='true'] {
  color: var(--accent-strong);
}
.key {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 14px;
  margin: 0 0 0 auto;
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
.k-line {
  width: 16px;
  height: 2px;
}
.k-line.planned {
  background: var(--accent);
}
.k-line.flown {
  background: var(--warning);
}
.k-area {
  width: 12px;
  height: 12px;
  border-radius: 3px;
  border: 1px solid;
}
.k-area.zone {
  background: var(--danger-soft);
  border-color: var(--danger);
}
.k-area.corridor {
  background: var(--success-soft);
  border-color: var(--success);
}
.k-burn {
  border: 5px solid transparent;
  border-top: 0;
  border-bottom: 9px solid var(--text);
}
.host {
  position: relative;
  flex: 1;
  min-height: 0;
  overflow: hidden;
  border-radius: var(--radius-sm);
  background: var(--bg);
  cursor: crosshair;
}
.host.dragging {
  cursor: grabbing;
}
svg {
  position: absolute;
  inset: 0;
  touch-action: none;
  user-select: none;
}
text {
  fill: var(--text-faint);
  font-size: 11px;
}
.name {
  fill: var(--text-muted);
  font-size: 12px;
}
.grid line {
  stroke: var(--border);
  stroke-opacity: 0.6;
}
.grid .zero {
  stroke: var(--border-strong);
  stroke-opacity: 1;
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
  fill-opacity: 0.25;
}
.target {
  fill: var(--text);
}
svg .planned,
svg .flown {
  fill: none;
  stroke: var(--accent);
  stroke-width: 2;
  stroke-linejoin: round;
  stroke-linecap: round;
}
svg .flown {
  stroke: var(--warning);
}
.burn {
  fill: var(--text);
  stroke: var(--bg);
  stroke-width: 1.5;
}
.goal {
  fill: var(--surface);
  stroke: var(--text);
  stroke-width: 1.5;
}
.goal.draft {
  stroke: var(--accent-strong);
  stroke-dasharray: 3 3;
}
.num {
  fill: var(--text);
  font-weight: 600;
}
.live {
  fill: var(--warning);
  stroke: var(--bg);
  stroke-width: 2;
}
.cursor {
  fill: var(--accent-strong);
  stroke: var(--bg);
  stroke-width: 2;
}
.bar {
  stroke: var(--text-muted);
  stroke-width: 2;
}
.tip {
  position: absolute;
  display: grid;
  gap: 2px;
  padding: 8px 10px;
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-sm);
  background: var(--surface);
  font-size: 12px;
  white-space: nowrap;
  pointer-events: none;
}
</style>
