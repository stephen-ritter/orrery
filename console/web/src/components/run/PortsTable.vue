<script setup lang="ts">
import { computed } from 'vue'
import type { GroundPorts } from '@/api/types'

/** One spacecraft's row: its COSMOS target and the ground ports COSMOS dials. */
export interface PortRow {
  name: string
  slot?: number
  target: string
  ports: Omit<GroundPorts, 'truth'> & { truth?: number }
}

const props = defineProps<{ rows: PortRow[]; truth?: boolean; hideSlot?: boolean }>()
const showSlot = computed(() => !props.hideSlot && props.rows.some((r) => r.slot !== undefined))
</script>

<template>
  <table class="table ports">
    <thead>
      <tr>
        <th>Spacecraft</th>
        <th title="The plugin installer may rename it">Default COSMOS target</th>
        <th v-if="showSlot" class="num">Slot</th>
        <th class="num" title="COSMOS reads telemetry here">Downlink</th>
        <th class="num" title="COSMOS sends commands here">Uplink</th>
        <th class="num" title="COSMOS's CFDP engine for this spacecraft">CFDP</th>
        <th v-if="truth" class="num" title="Simulation truth, telemetry only">Truth</th>
      </tr>
    </thead>
    <tbody>
      <tr v-for="r in rows" :key="r.name">
        <td class="mono">{{ r.name }}</td>
        <td class="mono strong">{{ r.target }}</td>
        <td v-if="showSlot" class="num mono faint">{{ r.slot }}</td>
        <td class="num mono">{{ r.ports.downlink }}</td>
        <td class="num mono">{{ r.ports.uplink }}</td>
        <td class="num mono">{{ r.ports.cfdp }}</td>
        <td v-if="truth" class="num mono">{{ r.ports.truth ?? '–' }}</td>
      </tr>
    </tbody>
  </table>
</template>

<style scoped>
.ports {
  font-size: 12.5px;
}
.num {
  text-align: right;
}
.strong {
  font-weight: 600;
}
</style>
