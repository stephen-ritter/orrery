<script setup lang="ts">
import { session } from '@/auth/session'
import { CircleCheck, CircleX, LoaderCircle, RefreshCw, RotateCcw } from 'lucide-vue-next'
import { computed, onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { api } from '@/api/client'
import type { SystemFacts } from '@/api/types'
import Modal from '@/components/ui/Modal.vue'
import { useToasts } from '@/stores/toasts'

const toasts = useToasts()
const facts = ref<SystemFacts | null>(null)
const loading = ref(false)
const confirmReset = ref(false)
const resetting = ref(false)

const ROLES: Record<string, string> = {
  firmware: 'builds flight software and keeps finished builds by stamp',
  world: 'runs the Basilisk world and the truth gateways',
  render: 'runs scryer for scenarios with cameras',
}

const busySlots = computed(() => (facts.value?.slots ?? []).filter((s) => s.state !== 'idle'))

async function refresh(): Promise<void> {
  loading.value = true
  try {
    facts.value = await api.system()
  } catch (err) {
    toasts.error(err, 'Could not read the system state')
  } finally {
    loading.value = false
  }
}

async function reset(): Promise<void> {
  resetting.value = true
  try {
    const result = await api.reset()
    if (result.exit_code === 0) toasts.success('Every service is idle')
    else toasts.error(new Error(result.output.trim().split('\n').at(-1) ?? `exit ${result.exit_code}`), 'Reset')
    confirmReset.value = false
    await refresh()
  } catch (err) {
    toasts.error(err, 'Reset failed')
  } finally {
    resetting.value = false
  }
}

onMounted(refresh)
</script>

<template>
  <div class="page">
    <div class="page-header">
      <div>
        <h1>System</h1>
        <p>The services that fly scenarios, and the flight slots spacecraft boot in.</p>
      </div>
      <button class="btn" :disabled="loading" @click="refresh">
        <LoaderCircle v-if="loading" class="spin" /><RefreshCw v-else />Refresh
      </button>
    </div>

    <div v-if="facts" class="grid">
      <section class="card box">
        <h2>Services</h2>
        <table class="table">
          <tbody>
            <tr v-for="(health, name) in facts.services" :key="name">
              <td>
                <component :is="health.ok ? CircleCheck : CircleX" :class="health.ok ? 'ok' : 'bad'" class="icon" />
              </td>
              <td>
                <div class="mono">{{ name }}</div>
                <div class="faint small">{{ health.ok ? (ROLES[name] ?? '') : health.error }}</div>
              </td>
            </tr>
          </tbody>
        </table>
      </section>

      <section class="card box">
        <h2>Flight computers</h2>
        <table class="table">
          <tbody>
            <tr v-for="c in facts.flight_computers" :key="c.url">
              <td>
                <component :is="c.error ? CircleX : CircleCheck" :class="c.error ? 'bad' : 'ok'" class="icon" />
              </td>
              <td class="mono">{{ c.url }}</td>
              <td class="faint small">{{ c.error ?? `slots ${c.slots?.[0]}–${c.slots?.[1]}` }}</td>
            </tr>
          </tbody>
        </table>
        <p class="faint small">
          {{ facts.slot_count }} slot{{ facts.slot_count === 1 ? '' : 's' }}: a scenario flies at most that many
          spacecraft.
        </p>
      </section>

      <section class="card box wide">
        <div class="head">
          <h2>Flight slots</h2>
          <button
            v-if="busySlots.length && !facts.active_runs.length && session.can('admin')"
            class="btn btn-danger btn-sm"
            @click="confirmReset = true"
          >
            <RotateCcw />Reset
          </button>
        </div>
        <p v-if="facts.active_runs.length" class="small">
          Flying
          <template v-for="(r, i) in facts.active_runs" :key="r.id"
            >{{ i ? ', ' : '' }}<RouterLink :to="`/runs/${r.id}`">{{ r.stem }}</RouterLink></template
          >.
        </p>
        <table class="table">
          <tbody>
            <tr v-for="s in facts.slots" :key="s.slot">
              <td class="mono">slot {{ s.slot }}</td>
              <td class="muted">{{ s.state }}</td>
              <td>{{ s.vehicle ?? '' }}</td>
              <td class="mono faint small">{{ s.stamp?.slice(0, 12) ?? '' }}</td>
              <td class="faint small">{{ s.boots > 1 ? `${s.boots} boots` : '' }}</td>
            </tr>
          </tbody>
        </table>
        <p v-if="busySlots.length && !facts.active_runs.length" class="faint small">
          These cores belong to no active run. Reset stops them, every world and every renderer.
        </p>
      </section>
    </div>

    <Modal :open="confirmReset" title="Reset the services" @close="confirmReset = false">
      <p>Stop every core, world and renderer? The services keep running and flight records are kept.</p>
      <template #footer>
        <button class="btn" @click="confirmReset = false">Cancel</button>
        <button class="btn btn-danger" :disabled="resetting" @click="reset"><RotateCcw />Reset</button>
      </template>
    </Modal>
  </div>
</template>

<style scoped>
.grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--space-4);
}
.box {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
  padding: var(--space-4) var(--space-5);
}
.wide {
  grid-column: 1 / -1;
}
.head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.icon {
  width: 18px;
  height: 18px;
}
.ok {
  color: var(--success);
}
.bad {
  color: var(--danger);
}
.small {
  font-size: 12px;
  margin: 0;
}
@media (max-width: 900px) {
  .grid {
    grid-template-columns: 1fr;
  }
}
</style>
