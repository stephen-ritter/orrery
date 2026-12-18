<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { api } from '@/api/client'
import type { CrewRun } from '@/api/types'
import { formatTime, statusLabel, statusTone } from '@/components/run/status'
import { isActive } from '@/stores/runs'
import { useToasts } from '@/stores/toasts'

const router = useRouter()
const toasts = useToasts()
const runs = ref<CrewRun[]>([])
const loaded = ref(false)
let timer: ReturnType<typeof setInterval> | undefined

async function refresh(): Promise<void> {
  try {
    runs.value = (await api.myRuns()).runs
  } catch (err) {
    toasts.error(err, 'Could not list your runs')
  } finally {
    loaded.value = true
  }
}

onMounted(() => {
  void refresh()
  timer = setInterval(() => void refresh(), 10_000)
})
onBeforeUnmount(() => clearInterval(timer))
</script>

<template>
  <div class="page">
    <div class="page-header">
      <div>
        <h1>My runs</h1>
        <p>Runs your instructor put you on, newest first. Fly your spacecraft from COSMOS.</p>
      </div>
    </div>

    <section class="card">
      <table v-if="runs.length" class="table">
        <thead>
          <tr>
            <th>Scenario</th>
            <th>Status</th>
            <th>Started</th>
            <th>Your spacecraft</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="r in runs" :key="r.id" class="clickable" @click="router.push(`/mine/${r.id}`)">
            <td>
              <div class="mono strong">{{ r.stem }}</div>
              <div class="faint small">{{ r.title }}</div>
            </td>
            <td>
              <span class="badge" :class="statusTone(r.status)">
                <span v-if="isActive(r.status)" class="dot pulse" />{{ statusLabel(r.status) }}
              </span>
            </td>
            <td class="muted">{{ formatTime(r.created) }}</td>
            <td>
              <span v-for="target in Object.values(r.targets)" :key="target" class="badge mono">{{ target }}</span>
            </td>
          </tr>
        </tbody>
      </table>
      <p v-else-if="loaded" class="faint empty">
        No run names you as crew yet. Your instructor adds you when they launch one.
      </p>
    </section>
  </div>
</template>

<style scoped>
.small {
  font-size: 12px;
}
.empty {
  margin: 0;
  padding: var(--space-4);
}
.badge + .badge {
  margin-left: var(--space-1);
}
</style>
