<script setup lang="ts">
import { LoaderCircle, RefreshCw, Trash2, Upload } from 'lucide-vue-next'
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from '@/api/client'
import type { PackDetail, PackEntry } from '@/api/types'
import { session } from '@/auth/session'
import { useToasts } from '@/stores/toasts'

const toasts = useToasts()
const route = useRoute()
const router = useRouter()
const packs = ref<PackEntry[]>([])
const detail = ref<PackDetail | null>(null)
const loading = ref(false)
const installing = ref(false)
const picker = ref<HTMLInputElement | null>(null)

const canInstall = computed(() => session.can('admin'))
const selectedRef = computed(() => (typeof route.query.pack === 'string' ? route.query.pack : ''))
const selected = computed<PackEntry | null>(
  () => packs.value.find((p) => p.ref === selectedRef.value) ?? packs.value[0] ?? null,
)

async function refresh(): Promise<void> {
  loading.value = true
  try {
    packs.value = (await api.packs()).packs
  } catch (err) {
    toasts.error(err, 'Could not read the installed packs')
  } finally {
    loading.value = false
  }
}

function select(ref: string): void {
  void router.replace({ query: { ...route.query, pack: ref } })
}

async function install(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  installing.value = true
  try {
    const record = await api.installPack(file)
    toasts.success(`Installed ${record.ref}`)
    await refresh()
    select(record.ref)
  } catch (err) {
    toasts.error(err, 'The pack was refused')
  } finally {
    installing.value = false
  }
}

async function remove(pack: PackEntry): Promise<void> {
  if (!window.confirm(`Remove ${pack.ref}? A scenario naming it is refused until it is reinstalled.`)) return
  try {
    await api.removePack(pack.ref)
    toasts.success(`Removed ${pack.ref}`)
    void router.replace({ query: {} })
    await refresh()
  } catch (err) {
    toasts.error(err, 'Remove failed')
  }
}

function hex(value: number): string {
  return `0x${value.toString(16).toUpperCase().padStart(4, '0')}`
}

watch(
  selected,
  async (pack) => {
    detail.value = null
    if (!pack) return
    try {
      detail.value = await api.pack(pack.ref)
    } catch (err) {
      toasts.error(err, `Could not read ${pack.ref}`)
    }
  },
  { immediate: true },
)
onMounted(() => void refresh())
</script>

<template>
  <div class="page">
    <div class="page-header">
      <div>
        <h1>Mission packs</h1>
        <p>
          A vehicle maker's flight software, flown unmodified beside orrery's link app, Basilisk modules, or
          both. A scenario flies one per spacecraft with <code>[pack]</code> and adds the modules of others
          with <code>[addons]</code>; see <code>docs/mission-packs.md</code> to build one.
        </p>
      </div>
      <div class="actions">
        <button class="btn" :disabled="loading" @click="refresh()">
          <LoaderCircle v-if="loading" class="spin" /><RefreshCw v-else />Refresh
        </button>
        <template v-if="canInstall">
          <input ref="picker" type="file" accept=".zip,application/zip" hidden @change="install" />
          <button class="btn btn-primary" :disabled="installing" @click="picker?.click()">
            <LoaderCircle v-if="installing" class="spin" /><Upload v-else />Install
          </button>
        </template>
      </div>
    </div>

    <div class="layout">
      <nav class="card list" aria-label="Packs">
        <p v-if="!packs.length" class="empty faint">No pack is installed.</p>
        <button
          v-for="p in packs"
          :key="p.ref"
          class="item"
          :class="{ on: selected?.ref === p.ref }"
          :aria-current="selected?.ref === p.ref"
          @click="select(p.ref)"
        >
          <span class="mono">{{ p.ref }}</span>
        </button>
      </nav>

      <section v-if="selected" class="card detail">
        <div class="detail-head">
          <h2 class="mono">{{ selected.ref }}</h2>
          <span class="badge">{{ selected.flight_stamp ? `contract ${selected.contract}` : 'modules only' }}</span>
          <div class="spacer" />
          <button v-if="canInstall" class="btn btn-sm btn-ghost" @click="remove(selected)"><Trash2 />Remove</button>
        </div>
        <p v-if="selected.description">{{ selected.description }}</p>
        <p v-for="(w, i) in detail?.warnings ?? []" :key="i" class="warning">{{ w }}</p>
        <dl class="facts">
          <dt>Uses</dt>
          <dd v-if="selected.flight_stamp">
            <code>[pack]</code> <code>&lt;spacecraft&gt; = "{{ selected.ref }}"</code>
          </dd>
          <dd v-else><code>[addons]</code> <code>packs = ["{{ selected.ref }}"]</code></dd>
          <template v-if="selected.flight_stamp">
            <dt>cFS</dt>
            <dd class="mono">{{ selected.cfs }}</dd>
            <dt>Actuators</dt>
            <dd>
              {{ selected.counts.wheel }} wheels, {{ selected.counts.thruster }} thrusters,
              {{ selected.counts.rod }} rods; the spacecraft must carry as many
            </dd>
            <dt>Ground</dt>
            <dd v-if="selected.ground">
              telemetry UDP {{ selected.ground.tlm_port }}+, commands UDP {{ selected.ground.cmd_port }}+
              <template v-if="selected.ground.enable_output">
                , output enable {{ hex(selected.ground.enable_output.mid) }} code
                {{ selected.ground.enable_output.code }}
    
          </template>
          </dd>
          <dd v-else class="faint">none: the spacecraft flies without a ground link</dd>
          </template>
          <template v-if="Object.keys(selected.wheels).length">
            <dt>Extensions</dt>
            <dd>
              <span v-for="file in Object.keys(selected.wheels)" :key="file" class="file mono">{{ file }}</span>
            </dd>
          </template>
          <template v-if="selected.models.length">
            <dt>Models</dt>
            <dd>
              <RouterLink v-for="m in selected.models" :key="m" :to="{ path: '/models', query: { model: m } }" class="mono">
                {{ m }}
              </RouterLink>
            </dd>
          </template>
          <dt>Installed</dt>
          <dd>{{ new Date(selected.installed * 1000).toLocaleString() }} by {{ selected.by }}</dd>
          <template v-if="selected.flight_stamp">
            <dt>Flight image</dt>
            <dd class="mono faint hash">{{ selected.flight_stamp }}</dd>
          </template>
        </dl>
        <details v-if="detail?.mapping">
          <summary>Compiled link map</summary>
          <pre class="mono map">{{ detail.mapping }}</pre>
        </details>
      </section>
    </div>
  </div>
</template>

<style scoped>
.actions {
  display: flex;
  gap: var(--space-2);
}
.layout {
  display: grid;
  grid-template-columns: minmax(200px, 260px) 1fr;
  gap: var(--space-4);
  align-items: start;
}
.list {
  padding: var(--space-3);
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.empty {
  margin: 0;
  font-size: 12px;
}
.item {
  display: flex;
  width: 100%;
  padding: 6px 8px;
  border: none;
  border-radius: 6px;
  background: none;
  color: var(--text);
  font: inherit;
  font-size: 13px;
  text-align: left;
  cursor: pointer;
}
.item:hover {
  background: var(--surface-hover);
}
.item.on {
  background: var(--accent-soft);
  color: var(--accent-strong);
}
.detail {
  padding: var(--space-4);
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
}
.detail p {
  margin: 0;
}
.detail-head {
  display: flex;
  align-items: center;
  gap: var(--space-2);
}
.detail-head h2 {
  margin: 0;
  font-size: 16px;
}
.spacer {
  flex: 1;
}
.facts {
  display: grid;
  grid-template-columns: max-content 1fr;
  gap: 6px var(--space-4);
  margin: 0;
  font-size: 13px;
}
.facts dt {
  color: var(--text-faint);
}
.facts dd {
  margin: 0;
  display: flex;
  flex-wrap: wrap;
  gap: 4px var(--space-3);
}
.hash {
  word-break: break-all;
  font-size: 11px;
}
.map {
  margin: var(--space-2) 0 0;
  padding: var(--space-3);
  font-size: 12px;
  background: var(--surface-sunken, var(--surface-hover));
  border-radius: 6px;
  overflow-x: auto;
}
.warning {
  font-size: 12.5px;
  color: var(--warning, #d97706);
}
</style>
