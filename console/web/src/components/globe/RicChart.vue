<script setup lang="ts">
import { LinesChart, ScatterChart } from 'echarts/charts'
import { DataZoomComponent, GridComponent } from 'echarts/components'
import * as echarts from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { Maximize2, ZoomOut } from 'lucide-vue-next'
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { nearestPoint, planeAxes, planeLimits, type Hit, type Plane } from '@/globe/chart'
import { norm } from '@/globe/math'
import { formatDistance, tickLabel, type Relative } from '@/globe/relative'
import { formatElapsed } from '@/globe/time'

echarts.use([LinesChart, ScatterChart, GridComponent, DataZoomComponent, CanvasRenderer])

/** One plane of relative motion, drawn by ECharts; hovering a point reads its values. */
const props = withDefaults(
  defineProps<{
    series: Relative[]
    plane: Plane
    reference: string
    /** A small square chart with no tick labels and no zoom. */
    compact?: boolean
    /** The same scale on both axes, so shapes are true. */
    equal?: boolean
    expandable?: boolean
  }>(),
  { compact: false, equal: false, expandable: false },
)
const emit = defineEmits<{ expand: []; scale: [metresPerPixel: number | null] }>()

const PICK_PX = 14
const TEXT = '#8b93a7'
const GRID_LINE = 'rgba(255, 255, 255, 0.06)'
const AXIS_LINE = 'rgba(168, 216, 255, 0.3)'

const host = ref<HTMLElement | null>(null)
const chart = shallowRef<echarts.ECharts | null>(null)
const size = ref({ width: 0, height: 0 })
const zoomed = ref(false)
let observer: ResizeObserver | null = null

const axes = computed(() => planeAxes(props.plane))
const margin = computed(() => (props.compact ? { l: 6, r: 6, t: 6, b: 6 } : { l: 70, r: 20, t: 14, b: 48 }))
const limits = computed(() =>
  planeLimits(
    props.series,
    props.plane,
    props.equal,
    size.value.width - margin.value.l - margin.value.r,
    size.value.height - margin.value.t - margin.value.b,
  ),
)

function axis(name: string, limit: number, x: boolean): Record<string, unknown> {
  return {
    type: 'value',
    min: -limit,
    max: limit,
    name: props.compact ? '' : name,
    nameLocation: 'middle',
    nameGap: x ? 30 : 54,
    nameTextStyle: { color: '#aab2c5', fontSize: 12 },
    splitNumber: props.compact ? 4 : x ? 8 : 6,
    axisLine: { onZero: true, lineStyle: { color: AXIS_LINE, type: 'dashed' } },
    axisTick: { show: false },
    axisLabel: {
      show: !props.compact,
      color: TEXT,
      fontSize: 11,
      formatter: (v: number) => tickLabel(v, limit),
      hideOverlap: true,
      // Zoomed axes end on arbitrary values; only the round ticks get labels.
      showMinLabel: false,
      showMaxLabel: false,
    },
    splitLine: { lineStyle: { color: GRID_LINE } },
  }
}

/** The current-position markers. */
function nowSeries(): Record<string, unknown> {
  const { x: ix, y: iy } = axes.value
  return {
    id: 'now',
    type: 'scatter',
    silent: true,
    z: 4,
    symbolSize: props.compact ? 7 : 10,
    data: props.series
      .filter((s) => s.path.length)
      .map((s) => ({ value: [s.ric[ix], s.ric[iy]], itemStyle: { color: s.color } })),
    itemStyle: { borderColor: '#000', borderWidth: 1.5 },
  }
}

/** Axes and every series; zoom state lives in ECharts and is left alone. */
function dataOption(): echarts.EChartsCoreOption {
  const { x: ix, y: iy, xName, xLetter, yName, yLetter } = axes.value
  const dot = props.compact ? 7 : 10
  // One series per colour, each trail a polyline in it: series count stays flat as fleets grow.
  const byColor = new Map<string, number[][][]>()
  for (const s of props.series) {
    if (s.path.length < 2) continue
    const coords = s.path.map((p) => [p.ric[ix], p.ric[iy]])
    const group = byColor.get(s.color)
    if (group) group.push(coords)
    else byColor.set(s.color, [coords])
  }
  return {
    xAxis: axis(`${xName} (${xLetter})`, limits.value.x, true),
    yAxis: axis(`${yName} (${yLetter})`, limits.value.y, false),
    series: [
      ...[...byColor].map(([color, paths]) => ({
        id: `paths-${color}`,
        type: 'lines',
        coordinateSystem: 'cartesian2d',
        polyline: true,
        // Large mode strokes each series as one path, which rasterises far faster.
        large: true,
        largeThreshold: 0,
        silent: true,
        clip: true,
        data: paths.map((coords) => ({ coords })),
        lineStyle: { color, width: props.compact ? 1.2 : 1.6, opacity: 0.85 },
        z: 2,
      })),
      nowSeries(),
      {
        id: 'origin',
        type: 'scatter',
        silent: true,
        z: 4,
        symbolSize: dot,
        data: [[0, 0]],
        itemStyle: { color: '#fff' },
      },
    ],
  }
}

function render(): void {
  chart.value?.setOption(dataOption(), { replaceMerge: ['series'], lazyUpdate: true })
  reportScale()
}

let reported = 0
/** Tell the parent how many metres one pixel spans, so paths are fetched fine enough. */
function reportScale(): void {
  const c = chart.value
  if (!c) return
  const a = c.convertFromPixel({ gridIndex: 0 }, [0, 0]) as number[] | null
  const b = c.convertFromPixel({ gridIndex: 0 }, [1, 1]) as number[] | null
  if (!a || !b) return
  // The finer axis sets the scale: a step off the line by that much moves a pixel on it.
  const scale = Math.min(Math.abs(b[0] - a[0]), Math.abs(b[1] - a[1]))
  if (!(scale > 0) || Math.abs(scale - reported) <= reported * 0.1) return
  reported = scale
  emit('scale', scale)
}

onMounted(() => {
  if (!host.value) return
  const c = echarts.init(host.value, null, { renderer: 'canvas' })
  c.setOption({
    animation: false,
    grid: { left: margin.value.l, right: margin.value.r, top: margin.value.t, bottom: margin.value.b },
    dataZoom: props.compact
      ? []
      : [
          { type: 'inside', xAxisIndex: 0, filterMode: 'none' },
          { type: 'inside', yAxisIndex: 0, filterMode: 'none' },
        ],
  })
  c.on('datazoom', () => {
    const zoom = (c.getOption().dataZoom ?? []) as { start?: number; end?: number }[]
    zoomed.value = zoom.some((z) => (z.start ?? 0) > 0 || (z.end ?? 100) < 100)
    hover.value = null
    reportScale()
  })
  chart.value = c
  observer = new ResizeObserver(([entry]) => {
    size.value = { width: entry.contentRect.width, height: entry.contentRect.height }
    c.resize()
  })
  observer.observe(host.value)
  render()
})
onBeforeUnmount(() => {
  emit('scale', null)
  observer?.disconnect()
  chart.value?.dispose()
})
watch(() => [props.series, props.plane, props.equal, limits.value], render)

function resetZoom(): void {
  chart.value?.dispatchAction({ type: 'dataZoom', dataZoomIndex: [0, 1], start: 0, end: 100 })
  zoomed.value = false
}

// ---- hover ------------------------------------------------------------------------------

const hover = ref<(Hit & { x: number; y: number }) | null>(null)
let pending: MouseEvent | null = null
let scheduled = false

function onMove(event: MouseEvent): void {
  if (event.buttons) {
    hover.value = null
    return
  }
  pending = event
  if (scheduled) return
  scheduled = true
  requestAnimationFrame(pick)
}

function leave(): void {
  pending = null
  hover.value = null
}

/** The nearest plotted point to the last cursor position, searched once per frame. */
function pick(): void {
  scheduled = false
  const event = pending
  pending = null
  const c = chart.value
  if (!event || !c || !host.value) return
  const rect = host.value.getBoundingClientRect()
  const x = event.clientX - rect.left
  const y = event.clientY - rect.top
  const at = c.convertFromPixel({ gridIndex: 0 }, [x, y]) as number[] | null
  const o = c.convertToPixel({ gridIndex: 0 }, [0, 0]) as number[] | null
  const u = c.convertToPixel({ gridIndex: 0 }, [1, 1]) as number[] | null
  if (!at || !o || !u) return
  const hit = nearestPoint(props.series, props.plane, at[0], at[1], u[0] - o[0], u[1] - o[1], PICK_PX)
  hover.value = hit ? { ...hit, x: x + hit.dx, y: y + hit.dy } : null
}

/** The tooltip sits beside the point, flipped to stay inside the chart. */
const tipStyle = computed(() => {
  const h = hover.value
  if (!h) return {}
  const { width, height } = size.value
  const left = h.x > width * 0.6
  const top = h.y > height * 0.6
  return {
    left: left ? undefined : `${h.x + 12}px`,
    right: left ? `${width - h.x + 12}px` : undefined,
    top: top ? undefined : `${h.y + 12}px`,
    bottom: top ? `${height - h.y + 12}px` : undefined,
  }
})
</script>

<template>
  <div class="chart" :class="{ compact }">
    <div
      ref="host"
      class="host"
      role="img"
      :aria-label="`${axes.yName} against ${axes.xName.toLowerCase()} relative to ${reference}`"
      @mousemove="onMove"
      @mouseleave="leave"
    />
    <template v-if="hover">
      <div v-if="!compact" class="cross v" :style="{ left: `${hover.x}px` }" />
      <div v-if="!compact" class="cross h" :style="{ top: `${hover.y}px` }" />
      <div class="ring" :style="{ left: `${hover.x}px`, top: `${hover.y}px`, borderColor: hover.series.color }" />
      <div class="tip" :style="tipStyle" role="tooltip">
        <div class="who"><span class="swatch" :style="{ background: hover.series.color }" />{{ hover.series.name }}</div>
        <div class="faint when">{{ formatElapsed(hover.point.t) }} · relative to {{ reference }}</div>
        <dl>
          <dt>R</dt>
          <dd>{{ formatDistance(hover.point.ric[0]) }}</dd>
          <dt>I</dt>
          <dd>{{ formatDistance(hover.point.ric[1]) }}</dd>
          <dt>C</dt>
          <dd>{{ formatDistance(hover.point.ric[2]) }}</dd>
          <dt>Range</dt>
          <dd>{{ formatDistance(norm(hover.point.ric)) }}</dd>
        </dl>
      </div>
    </template>
    <span v-if="compact" class="axis-label i">{{ axes.xLetter }}</span>
    <span v-if="compact" class="axis-label y">{{ axes.yLetter }}</span>
    <div class="buttons">
      <button v-if="zoomed" class="icon-btn" aria-label="Reset zoom" title="Reset zoom" @click="resetZoom"><ZoomOut /></button>
      <button
        v-if="expandable"
        class="icon-btn expand"
        :aria-label="`Open the ${axes.yName.toLowerCase()} plot full screen`"
        title="Full screen"
        @click="$emit('expand')"
      >
        <Maximize2 />
      </button>
    </div>
  </div>
</template>

<style scoped>
.chart {
  position: relative;
  width: 100%;
  height: 100%;
  min-height: 0;
}
.host {
  width: 100%;
  height: 100%;
  cursor: crosshair;
}
.compact .host {
  height: auto;
  aspect-ratio: 1;
  background: rgba(255, 255, 255, 0.02);
  border: 1px solid rgba(255, 255, 255, 0.08);
}
.chart:not(.compact) .host {
  cursor: grab;
}
.cross {
  position: absolute;
  pointer-events: none;
}
.cross.v {
  top: 0;
  bottom: 0;
  border-left: 1px dashed rgba(255, 255, 255, 0.25);
}
.cross.h {
  left: 0;
  right: 0;
  border-top: 1px dashed rgba(255, 255, 255, 0.25);
}
.ring {
  position: absolute;
  width: 14px;
  height: 14px;
  margin: -9px 0 0 -9px;
  border: 2px solid;
  border-radius: 50%;
  pointer-events: none;
}
.axis-label {
  position: absolute;
  color: rgba(168, 216, 255, 0.7);
  font-size: 10px;
  font-weight: 600;
  pointer-events: none;
}
.axis-label.i {
  right: 4px;
  top: calc(50% - 14px);
}
.axis-label.y {
  left: calc(50% + 4px);
  top: 2px;
}
.tip {
  position: absolute;
  z-index: 5;
  min-width: 150px;
  padding: 8px 10px;
  border-radius: 8px;
  background: rgba(14, 16, 24, 0.95);
  border: 1px solid rgba(255, 255, 255, 0.12);
  box-shadow: 0 8px 24px rgba(0, 0, 0, 0.5);
  color: #e7eaf2;
  font-size: 12px;
  pointer-events: none;
  white-space: nowrap;
}
.who {
  display: flex;
  align-items: center;
  gap: 6px;
  font-weight: 600;
}
.swatch {
  width: 8px;
  height: 8px;
  border-radius: 50%;
}
.when {
  margin: 2px 0 6px;
  font-size: 11px;
}
dl {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 2px 12px;
  margin: 0;
}
dt {
  color: #9aa3b8;
}
dd {
  margin: 0;
  text-align: right;
  font-family: var(--font-mono, monospace);
  font-variant-numeric: tabular-nums;
}
.buttons {
  position: absolute;
  top: 2px;
  right: 2px;
  display: flex;
  gap: 4px;
}
.icon-btn {
  display: grid;
  place-items: center;
  width: 22px;
  height: 22px;
  border: none;
  border-radius: 5px;
  background: rgba(0, 0, 0, 0.4);
  color: #c8cfdd;
  cursor: pointer;
  opacity: 0.75;
}
.icon-btn:hover {
  opacity: 1;
  background: rgba(124, 140, 255, 0.3);
}
.icon-btn svg {
  width: 13px;
  height: 13px;
}
</style>
