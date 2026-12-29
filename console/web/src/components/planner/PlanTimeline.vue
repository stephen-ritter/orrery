<script setup lang="ts">
// Burns, holds, passes and eclipses of a prediction, one lane each, on the charts' clock.
import { computed, ref } from 'vue'
import type { PredictionSummary } from '@/api/types'
import { lanes, type Span } from '@/globe/planner'
import { formatElapsed } from '@/globe/time'
import { GUTTER_LEFT, GUTTER_RIGHT } from './layout'

const props = defineProps<{ summary: PredictionSummary; now: number | null }>()
const at = defineModel<number | null>('at', { required: true })

const rows = computed(() => lanes(props.summary))
const from = computed(() => props.summary.from.t)
const length = computed(() => Math.max(props.summary.until - from.value, 1e-9))
const percent = (t: number) => Math.min(Math.max(((t - from.value) / length.value) * 100, 0), 100)
const over = ref<Span | null>(null)
const text = (s: Span) =>
  `${s.label}, ${formatElapsed(s.from)}${s.until - s.from >= 60 ? ` to ${formatElapsed(s.until)}` : s.until > s.from ? `, ${(s.until - s.from).toFixed(1)} s` : ''}`
function enter(s: Span): void {
  over.value = s
  at.value = s.from
}
function leave(): void {
  over.value = null
  at.value = null
}
</script>

<template>
  <div v-if="rows.length" class="timeline" :style="{ '--left': `${GUTTER_LEFT}px`, '--right': `${GUTTER_RIGHT}px` }">
    <div v-for="row in rows" :key="row.name" class="lane">
      <span class="who">{{ row.name }}</span>
      <div class="track">
        <button
          v-for="(s, k) in row.spans"
          :key="k"
          class="span"
          :class="row.kind"
          :style="{ left: `${percent(s.from)}%`, width: `${percent(s.until) - percent(s.from)}%` }"
          :aria-label="text(s)"
          @mouseenter="enter(s)"
          @focus="enter(s)"
          @mouseleave="leave"
          @blur="leave"
        />
        <i v-if="now !== null && now >= from && now <= summary.until" class="now" :style="{ left: `${percent(now)}%` }" />
        <i v-if="at !== null" class="cross" :style="{ left: `${percent(at)}%` }" />
      </div>
    </div>
    <p class="over" :class="{ faint: !over }">{{ over ? text(over) : 'Point at a mark for what it is.' }}</p>
  </div>
</template>

<style scoped>
.timeline {
  display: grid;
  gap: 2px;
}
.lane {
  display: grid;
  grid-template-columns: var(--left) 1fr;
  align-items: center;
  padding-right: var(--right);
  height: 20px;
}
.who {
  padding-right: 8px;
  font-size: 11px;
  color: var(--text-muted);
  text-align: right;
}
.track {
  position: relative;
  height: 12px;
  border-radius: 3px;
  background: var(--surface-2);
}
.span {
  position: absolute;
  top: 0;
  bottom: 0;
  min-width: 5px;
  padding: 0;
  border: none;
  border-radius: 2px;
  background: var(--accent);
  cursor: default;
}
.span::after {
  content: '';
  position: absolute;
  inset: -4px -6px;
}
.span.burn {
  background: var(--text);
}
.span.hold {
  background: var(--accent);
}
.span.rule {
  background: var(--danger);
}
.span.pass {
  background: var(--teal);
}
.span.eclipse {
  background: var(--text-faint);
}
.span:focus-visible {
  outline: 2px solid var(--accent-strong);
}
.now,
.cross {
  position: absolute;
  top: -4px;
  bottom: -4px;
  width: 1px;
  background: var(--text-muted);
  pointer-events: none;
}
.now {
  width: 2px;
  background: var(--warning);
}
.over {
  min-height: 18px;
  margin: 2px 0 0 var(--left);
  font-size: 12px;
}
</style>
