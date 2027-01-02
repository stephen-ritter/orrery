<script setup lang="ts">
import { Camera, Copy, FileWarning, LoaderCircle, Lock, Plus, Rocket, Route, Search, Trash2 } from 'lucide-vue-next'
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { api } from '@/api/client'
import { session } from '@/auth/session'
import type { Library, ScenarioSummary } from '@/api/types'
import Modal from '@/components/ui/Modal.vue'
import NewScenarioDialog from '@/components/ui/NewScenarioDialog.vue'
import { useToasts } from '@/stores/toasts'

const router = useRouter()
const toasts = useToasts()
const scenarios = ref<ScenarioSummary[]>([])
const libraries = ref<Library[]>([])
const loading = ref(true)
const query = ref('')
const creating = ref(false)
const createSource = ref<string | null>(null)
const deleting = ref<ScenarioSummary | null>(null)

async function refresh(): Promise<void> {
  try {
    const data = await api.scenarios()
    scenarios.value = data.scenarios
    libraries.value = data.libraries
  } catch (err) {
    toasts.error(err, 'Could not list scenarios')
  } finally {
    loading.value = false
  }
}

onMounted(refresh)

const groups = computed(() => {
  const q = query.value.trim().toLowerCase()
  const match = (s: ScenarioSummary) =>
    !q ||
    s.stem.toLowerCase().includes(q) ||
    (s.title ?? '').toLowerCase().includes(q) ||
    (s.spacecraft ?? []).some((v) => v.toLowerCase().includes(q))
  return libraries.value.map((lib) => ({
    lib,
    items: scenarios.value.filter((s) => s.library === lib.key && match(s)),
  }))
})

function open(s: ScenarioSummary): void {
  void router.push(`/scenarios/${s.library}/${s.stem}`)
}

/** The scenario being opened for planning, by id. */
const planning = ref<string | null>(null)
async function plan(s: ScenarioSummary): Promise<void> {
  planning.value = s.id
  try {
    const { text } = await api.scenario(s.id)
    const draft = await api.openDraft({ scenario_id: s.id, stem: s.stem, text })
    await router.push(`/drafts/${draft.id}`)
  } catch (err) {
    toasts.error(err, 'Could not open the scenario for planning')
  } finally {
    planning.value = null
  }
}

function duplicate(s: ScenarioSummary): void {
  createSource.value = s.id
  creating.value = true
}

function startNew(): void {
  createSource.value = null
  creating.value = true
}

async function onCreated(id: string): Promise<void> {
  creating.value = false
  await router.push(`/scenarios/${id}`)
}

async function confirmDelete(): Promise<void> {
  const target = deleting.value
  if (!target) return
  try {
    await api.deleteScenario(target.id, target.etag)
    toasts.success(`Deleted ${target.stem}`)
    deleting.value = null
    await refresh()
  } catch (err) {
    toasts.error(err, 'Delete failed')
  }
}

function modified(ts: number): string {
  return new Date(ts * 1000).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' })
}
</script>

<template>
  <div class="page">
    <div class="page-header">
      <div>
        <h1>Scenarios</h1>
        <p>Each file defines a fleet: its spacecraft, environment, cameras and ground stations.</p>
      </div>
      <div class="actions">
        <label class="search">
          <Search />
          <input v-model="query" class="input" placeholder="Search scenarios or spacecraft" aria-label="Search scenarios" />
        </label>
        <button class="btn btn-primary" @click="startNew"><Plus />New scenario</button>
      </div>
    </div>

    <div v-if="loading" class="empty">Loading…</div>
    <template v-else>
      <section v-for="{ lib, items } in groups" :key="lib.key" class="group">
        <div class="group-head">
          <h2>{{ lib.title }}</h2>
          <span class="badge">{{ items.length }}</span>
          <span v-if="!lib.writable" class="badge" title="Duplicate a scenario to edit it"><Lock />read-only</span>
          <span class="faint mono path" :title="lib.root">{{ lib.root }}</span>
        </div>
        <div v-if="items.length === 0" class="empty card">
          <Rocket />
          <span v-if="lib.key === 'mine' && !query">No scenarios yet. Create one, or duplicate an example.</span>
          <span v-else>Nothing matches.</span>
        </div>
        <div v-else class="grid">
          <article
            v-for="s in items"
            :key="s.id"
            class="tile card"
            tabindex="0"
            role="link"
            :aria-label="`Open ${s.stem}`"
            @click="open(s)"
            @keydown.enter="open(s)"
          >
            <div class="tile-head">
              <div class="names">
                <h3 class="mono">{{ s.stem }}</h3>
                <p class="muted title">{{ s.title || 'Untitled simulation' }}</p>
              </div>
              <div class="tile-actions" @click.stop>
                <button class="btn btn-ghost btn-icon btn-sm" title="Duplicate" :aria-label="`Duplicate ${s.stem}`" @click="duplicate(s)">
                  <Copy />
                </button>
                <button
                  v-if="s.writable"
                  class="btn btn-ghost btn-icon btn-sm"
                  title="Delete"
                  :aria-label="`Delete ${s.stem}`"
                  @click="deleting = s"
                >
                  <Trash2 />
                </button>
              </div>
            </div>
            <div v-if="s.parse_error" class="badge badge-danger"><FileWarning />does not parse</div>
            <div v-else class="chips">
              <span v-for="v in s.spacecraft" :key="v" class="badge badge-accent">{{ v }}</span>
              <span v-if="s.cameras?.length" class="badge badge-teal"><Camera />{{ s.cameras.length }}</span>
            </div>
            <div class="tile-foot faint">
              <span>{{ s.duration ? `${s.duration} s` : 'no duration' }}</span>
              <span>{{ modified(s.modified) }}</span>
              <button
                v-if="session.can('instructor') && !s.parse_error"
                class="btn btn-sm"
                title="Plan routes and burns from the scenario's start, before anything flies"
                :aria-label="`Plan ${s.stem} before launch`"
                :disabled="planning !== null"
                @click.stop="plan(s)"
                @keydown.enter.stop
              >
                <LoaderCircle v-if="planning === s.id" class="spin" /><Route v-else />Plan
              </button>
            </div>
          </article>
        </div>
      </section>
    </template>

    <NewScenarioDialog
      :open="creating"
      :scenarios="scenarios"
      :source="createSource"
      @close="creating = false"
      @created="onCreated"
    />

    <Modal :open="!!deleting" title="Delete scenario" @close="deleting = null">
      <p>
        Delete <code>{{ deleting?.stem }}.toml</code> from My scenarios? Runs that flew it keep their
        own copy.
      </p>
      <template #footer>
        <button class="btn" @click="deleting = null">Cancel</button>
        <button class="btn btn-danger" @click="confirmDelete"><Trash2 />Delete</button>
      </template>
    </Modal>
  </div>
</template>

<style scoped>
.actions {
  display: flex;
  gap: var(--space-3);
}
.search {
  position: relative;
  width: 300px;
}
.search svg {
  position: absolute;
  left: 10px;
  top: 8px;
  width: 16px;
  height: 16px;
  color: var(--text-faint);
}
.search .input {
  padding-left: 34px;
}
.group {
  margin-bottom: var(--space-6);
}
.group-head {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  margin-bottom: var(--space-3);
}
.path {
  margin-left: auto;
  font-size: 11px;
  max-width: 50%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
  gap: var(--space-3);
}
.tile {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
  padding: var(--space-4);
  cursor: pointer;
  transition:
    border-color var(--transition),
    transform var(--transition);
}
.tile:hover,
.tile:focus-visible {
  border-color: var(--border-strong);
  outline: none;
}
.tile:focus-visible {
  box-shadow: var(--focus);
}
.tile-head {
  display: flex;
  gap: var(--space-2);
}
.names {
  flex: 1;
  min-width: 0;
}
.names h3 {
  font-size: 14px;
  overflow: hidden;
  text-overflow: ellipsis;
}
.title {
  margin: 2px 0 0;
  font-size: 13px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.tile-actions {
  display: flex;
  opacity: 0;
  transition: opacity var(--transition);
}
.tile:hover .tile-actions,
.tile:focus-within .tile-actions {
  opacity: 1;
}
.chips {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-1);
  min-height: 22px;
}
.tile-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 12px;
}
</style>
