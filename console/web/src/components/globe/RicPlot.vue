<script setup lang="ts">
import { ChevronDown, ChevronUp } from 'lucide-vue-next'
import { computed } from 'vue'
import RicChart from '@/components/globe/RicChart.vue'
import RicReadout from '@/components/globe/RicReadout.vue'
import { PLANES, type Plane } from '@/globe/chart'
import type { Relative } from '@/globe/relative'

/** The formation in the reference spacecraft's RIC frame: a small chart per plane and a pickable readout. */
const props = defineProps<{
  rows: Relative[]
  reference: string
  /** Spacecraft left out of the plots. */
  hidden: number[]
  /** Only the header shows. */
  collapsed?: boolean
}>()
const emit = defineEmits<{
  'update:hidden': [indices: number[]]
  'update:collapsed': [collapsed: boolean]
  expand: [plane: Plane]
  scale: [key: string, metresPerPixel: number | null]
}>()

const shown = computed(() => props.rows.filter((r) => r.path.length))

function toggle(): void {
  emit('update:collapsed', !props.collapsed)
}
</script>

<template>
  <section class="ric card" :class="{ collapsed }" aria-label="Relative motion in the RIC frame">
    <header>
      <span class="title">RIC · relative to <strong>{{ reference }}</strong></span>
      <button
        class="icon-btn"
        :aria-expanded="!collapsed"
        :aria-label="collapsed ? 'Show the RIC plots' : 'Hide the RIC plots'"
        :title="collapsed ? 'Show' : 'Hide'"
        @click="toggle"
      >
        <component :is="collapsed ? ChevronUp : ChevronDown" />
      </button>
    </header>
    <template v-if="!collapsed">
      <p v-if="!rows.length" class="faint empty-note">One spacecraft: nothing flies relative to it.</p>
      <template v-else>
        <div class="planes">
          <figure v-for="p in PLANES" :key="p.value">
            <RicChart
              :series="shown"
              :plane="p.value"
              :reference="reference"
              compact
              expandable
              @expand="$emit('expand', p.value)"
              @scale="$emit('scale', `panel:${p.value}`, $event)"
            />
            <figcaption class="faint">{{ p.label }}</figcaption>
          </figure>
        </div>
        <RicReadout :rows="rows" :hidden="hidden" @update:hidden="$emit('update:hidden', $event)" />
      </template>
    </template>
  </section>
</template>

<style scoped>
.ric {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  padding: var(--space-3);
  background: rgba(10, 12, 18, 0.82);
  backdrop-filter: blur(10px);
  border-color: rgba(255, 255, 255, 0.08);
  color: #e7eaf2;
}
/* The panel scrolls when short; its parts keep their height rather than overlap. */
.ric > * {
  flex: none;
}
.ric.collapsed {
  padding-block: var(--space-2);
}
header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-2);
  font-size: 12.5px;
}
.title strong {
  font-weight: 600;
}
.icon-btn {
  display: grid;
  place-items: center;
  width: 24px;
  height: 24px;
  border: none;
  border-radius: 5px;
  background: transparent;
  color: #c8cfdd;
  cursor: pointer;
}
.icon-btn:hover {
  background: rgba(124, 140, 255, 0.25);
}
.icon-btn svg {
  width: 15px;
  height: 15px;
}
.planes {
  display: flex;
  gap: var(--space-2);
}
figure {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin: 0;
  flex: 1;
  min-width: 0;
}
figcaption {
  text-align: center;
  font-size: 11px;
}
.empty-note {
  margin: 0;
  font-size: 12px;
}
</style>
