<script setup lang="ts">
// The run's predictions and plans, newest first, each with how it came out.
import { LoaderCircle } from 'lucide-vue-next'
import { computed } from 'vue'
import type { Prediction } from '@/api/types'
import { formatElapsed } from '@/globe/time'

const props = defineProps<{ predictions: Prediction[] }>()
const chosen = defineModel<string>({ required: true })
const newest = computed(() => [...props.predictions].reverse())

function kind(p: Prediction): string {
  if (p.route) return `Route, ${p.route.goals.length} goal${p.route.goals.length > 1 ? 's' : ''}`
  return p.plan.length ? `${p.plan.length} burn${p.plan.length > 1 ? 's' : ''} by hand` : 'Coast'
}
function badge(p: Prediction): { text: string; tone: string } | null {
  if (p.state === 'running') return null
  if (p.state === 'failed') return { text: 'failed', tone: 'badge-danger' }
  if (p.flight) return { text: p.flight.state, tone: p.flight.state === 'flying' ? 'badge-warning' : '' }
  if (p.summary?.safety?.violations.length) return { text: 'breaks rules', tone: 'badge-danger' }
  if (p.summary?.route) return p.summary.route.met ? { text: 'meets goals', tone: 'badge-success' } : { text: 'misses', tone: 'badge-danger' }
  return null
}
</script>

<template>
  <ul class="plans" aria-label="Predictions and plans">
    <li v-for="p in newest" :key="p.id">
      <button :class="{ on: p.id === chosen }" :aria-pressed="p.id === chosen" @click="chosen = p.id">
        <span class="top">
          <strong>{{ kind(p) }}</strong>
          <LoaderCircle v-if="p.state === 'running'" class="spin" aria-label="Being worked out" />
          <span v-else-if="badge(p)" class="badge" :class="badge(p)!.tone">{{ badge(p)!.text }}</span>
        </span>
        <span class="faint">{{ p.id }} · from {{ formatElapsed(p.from.t) }}<template v-if="p.start === 'truth'"> · truth</template></span>
      </button>
    </li>
  </ul>
</template>

<style scoped>
.plans {
  display: grid;
  align-content: start;
  gap: 4px;
  margin: 0;
  padding: 0;
  list-style: none;
}
button {
  display: grid;
  gap: 2px;
  width: 100%;
  padding: 8px 10px;
  color: inherit;
  font: inherit;
  font-size: 12px;
  text-align: left;
  background: none;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  cursor: pointer;
}
button:hover {
  background: var(--surface-hover);
}
button.on {
  background: var(--accent-soft);
  border-color: var(--accent);
}
button:focus-visible {
  outline: none;
  box-shadow: var(--focus);
}
.top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  min-height: 22px;
}
strong {
  font-size: 13px;
  font-weight: 500;
}
.badge {
  height: 19px;
  font-size: 11px;
}
svg {
  width: 14px;
  height: 14px;
}
</style>
