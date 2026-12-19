<script setup lang="ts">
import { LoaderCircle, RefreshCw } from 'lucide-vue-next'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { api } from '@/api/client'
import type { SlotRow } from '@/api/types'
import { useToasts } from '@/stores/toasts'

const REFRESH_MS = 5000
const host = window.location.hostname

const toasts = useToasts()
const rows = ref<SlotRow[] | null>(null)
const loading = ref(false)
const showFree = ref(localStorage.getItem('orrery-ports-free') === '1')
let timer = 0

const shown = computed(() => (rows.value ?? []).filter((r) => showFree.value || r.state !== 'free'))
const free = computed(() => (rows.value ?? []).filter((r) => r.state === 'free').length)

async function refresh(quiet = false): Promise<void> {
  loading.value = !quiet
  try {
    rows.value = (await api.ports()).slots
  } catch (err) {
    if (!quiet) toasts.error(err, 'Could not read the ground ports')
  } finally {
    loading.value = false
  }
}

function toggleFree(): void {
  showFree.value = !showFree.value
  localStorage.setItem('orrery-ports-free', showFree.value ? '1' : '0')
}

function until(expires: number | undefined): string {
  return expires ? new Date(expires * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : ''
}

onMounted(() => {
  void refresh()
  timer = window.setInterval(() => void refresh(true), REFRESH_MS)
})
onBeforeUnmount(() => window.clearInterval(timer))
</script>

<template>
  <div class="page">
    <div class="page-header">
      <div>
        <h1>Ground ports</h1>
        <p>
          Which spacecraft answers on which port. Point each COSMOS interface at orrery's address and the port listed
          for its target.
        </p>
      </div>
      <button class="btn" :disabled="loading" @click="refresh()">
        <LoaderCircle v-if="loading" class="spin" /><RefreshCw v-else />Refresh
      </button>
    </div>

    <section class="card box">
      <div class="head">
        <p class="small faint">
          <template v-if="rows">{{ rows.length - free }} of {{ rows.length }} flight slots in use.</template>
        </p>
        <label class="toggle">
          <button class="switch" role="switch" :aria-checked="showFree" @click="toggleFree" />
          Show free slots
        </label>
      </div>
      <p v-if="rows && !shown.length" class="faint">No slot is flying or reserved.</p>
      <table v-else-if="rows" class="table">
        <thead>
          <tr>
            <th class="num">Slot</th>
            <th>Held by</th>
            <th>Spacecraft</th>
            <th title="The plugin installer may rename it">Default COSMOS target</th>
            <th class="num" title="COSMOS reads telemetry here">Downlink</th>
            <th class="num" title="COSMOS sends commands here">Uplink</th>
            <th class="num" title="COSMOS's CFDP engine for this spacecraft">CFDP</th>
            <th class="num" title="Simulation truth, telemetry only">Truth</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="r in shown" :key="r.slot" :class="r.state">
            <td class="num mono faint">{{ r.slot }}</td>
            <td>
              <template v-if="r.state === 'flying'">
                <RouterLink :to="`/runs/${r.run}`">{{ r.stem }}</RouterLink>
                <span class="badge badge-success">{{ r.status }}</span>
              </template>
              <template v-else-if="r.state === 'reserved'">
                {{ r.stem }}
                <span class="badge badge-warning" :title="r.owner ? `reserved by ${r.owner}` : undefined">
                  reserved until {{ until(r.expires) }}
                </span>
              </template>
              <span v-else class="faint">free</span>
            </td>
            <td class="mono">{{ r.name ?? '' }}</td>
            <td class="mono strong">{{ r.target ?? '' }}</td>
            <td class="num mono">{{ r.ports.downlink }}</td>
            <td class="num mono">{{ r.ports.uplink }}</td>
            <td class="num mono">{{ r.ports.cfdp }}</td>
            <td class="num mono">{{ r.ports.truth }}</td>
          </tr>
        </tbody>
      </table>
      <p class="small faint">
        Ports are on the host that runs orrery's link and world services, usually the one this page came from:
        <code>{{ host }}</code>. A run keeps its slots until it ends, and a scenario gets the same slots next time
        when they are free. A Fly dialog holds its slots while it is open.
      </p>
    </section>
  </div>
</template>

<style scoped>
.box {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
  padding: var(--space-4);
}
.head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.head p {
  margin: 0;
}
.toggle {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  font-size: 13px;
}
.num {
  text-align: right;
}
.strong {
  font-weight: 600;
}
tr.free td {
  color: var(--text-faint);
}
.badge {
  margin-left: var(--space-2);
}
</style>
