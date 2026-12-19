<script setup lang="ts">
import { LoaderCircle, RefreshCw, Trash2, Upload } from 'lucide-vue-next'
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import type { ModelEntry } from '@/api/types'
import { session } from '@/auth/session'
import ModelPreview from '@/components/models/ModelPreview.vue'
import UploadModelDialog from '@/components/models/UploadModelDialog.vue'
import { useModelsStore } from '@/stores/models'
import { useToasts } from '@/stores/toasts'

const LIBRARIES = { mine: 'My models', examples: 'Examples', builtin: 'Drawn by scryer' } as const

const models = useModelsStore()
const toasts = useToasts()
const route = useRoute()
const router = useRouter()
const uploading = ref(false)
const replacing = ref<string | undefined>()
const loading = ref(false)

const selectedName = computed(() => (typeof route.query.model === 'string' ? route.query.model : ''))
const selected = computed<ModelEntry | null>(
  () => (selectedName.value ? models.find(selectedName.value) : null) ?? models.models[0] ?? null,
)
const groups = computed(() =>
  (Object.keys(LIBRARIES) as (keyof typeof LIBRARIES)[])
    .map((library) => ({ library, label: LIBRARIES[library], items: models.models.filter((m) => m.library === library) }))
    .filter((g) => g.items.length || g.library === 'mine'),
)
const canEdit = computed(() => session.can('author'))

async function refresh(): Promise<void> {
  loading.value = true
  await models.refresh()
  loading.value = false
  if (models.error) toasts.error(models.error, 'Could not read the model store')
}

function select(name: string): void {
  void router.replace({ query: { ...route.query, model: name } })
}

function openUpload(name?: string): void {
  replacing.value = name
  uploading.value = true
}

function uploaded(model: ModelEntry): void {
  toasts.success(`Stored ${model.name}`)
  select(model.name)
}

async function remove(model: ModelEntry): Promise<void> {
  if (!window.confirm(`Delete ${model.name}? A run of a scenario naming it is refused until a model of that name is uploaded.`)) return
  try {
    await models.remove(model.name)
    toasts.success(`Deleted ${model.name}`)
    void router.replace({ query: {} })
  } catch (err) {
    toasts.error(err, 'Delete failed')
  }
}

function size(model: ModelEntry): string {
  const s = model.summary.size_m
  return s ? `${s.map((v) => v.toFixed(2)).join(' × ')} m` : ''
}

function kib(bytes: number): string {
  return bytes < 1024 * 1024 ? `${(bytes / 1024).toFixed(1)} KiB` : `${(bytes / 1024 / 1024).toFixed(1)} MiB`
}

onMounted(() => void refresh())
watch(selectedName, (name) => {
  if (name && models.loaded && !models.find(name)) toasts.error(`No model named ${name}`)
})
</script>

<template>
  <div class="page">
    <div class="page-header">
      <div>
        <h1>Spacecraft models</h1>
        <p>
          The shapes cameras render. A scenario picks one per spacecraft with
          <code>[spacecraft.viz] model_key</code>; a run keeps the exact files it rendered.
        </p>
      </div>
      <div class="actions">
        <button class="btn" :disabled="loading" @click="refresh()">
          <LoaderCircle v-if="loading" class="spin" /><RefreshCw v-else />Refresh
        </button>
        <button v-if="canEdit" class="btn btn-primary" @click="openUpload()"><Upload />Upload</button>
      </div>
    </div>

    <div class="layout">
      <nav class="card list" aria-label="Models">
        <section v-for="g in groups" :key="g.library">
          <h2 class="group">{{ g.label }}</h2>
          <p v-if="!g.items.length" class="empty faint">Nothing uploaded yet.</p>
          <button
            v-for="m in g.items"
            :key="m.name"
            class="item"
            :class="{ on: selected?.name === m.name }"
            :aria-current="selected?.name === m.name"
            @click="select(m.name)"
          >
            <span class="mono">{{ m.name }}</span>
            <span class="faint">{{ size(m) }}</span>
          </button>
        </section>
      </nav>

      <section v-if="selected" class="card detail">
        <div class="detail-head">
          <h2 class="mono">{{ selected.name }}</h2>
          <span class="badge">{{ LIBRARIES[selected.library] }}</span>
          <div class="spacer" />
          <template v-if="canEdit && selected.writable">
            <button class="btn btn-sm" @click="openUpload(selected.name)"><Upload />Replace</button>
            <button class="btn btn-sm btn-ghost" @click="remove(selected)"><Trash2 />Delete</button>
          </template>
        </div>
        <ModelPreview :model="selected" height="420px" />
        <p v-for="(w, i) in selected.warnings ?? []" :key="i" class="warning">{{ w }}</p>
        <dl v-if="selected.summary.obj" class="facts">
          <dt>Size</dt>
          <dd class="mono">{{ size(selected) }}</dd>
          <template v-if="selected.summary.source">
            <dt>Converted from</dt>
            <dd class="mono">{{ selected.summary.source }}</dd>
          </template>
          <dt>Triangles</dt>
          <dd class="mono">{{ selected.summary.triangles?.toLocaleString() }}</dd>
          <dt>Files</dt>
          <dd>
            <span v-for="(bytes, file) in selected.summary.files" :key="file" class="file mono">
              {{ file }} <span class="faint">{{ kib(bytes) }}</span>
            </span>
          </dd>
          <dt>Uses</dt>
          <dd><code>model_key = "{{ selected.name }}"</code></dd>
          <dt>Content hash</dt>
          <dd class="mono faint hash">{{ selected.sha256 }}</dd>
        </dl>
        <p v-else class="faint">
          scryer draws <code>{{ selected.name }}</code> from its own geometry; there are no files to show.
        </p>
      </section>
    </div>

    <UploadModelDialog :open="uploading" :name="replacing" @close="uploading = false" @uploaded="uploaded" />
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
  gap: var(--space-3);
}
.group {
  margin: 0 0 4px;
  font-size: 11px;
  text-transform: uppercase;
  letter-spacing: 0.06em;
  color: var(--text-faint);
}
.empty {
  margin: 0;
  font-size: 12px;
}
.item {
  display: flex;
  justify-content: space-between;
  gap: var(--space-2);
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
.warning {
  margin: 0;
  font-size: 12.5px;
  color: var(--warning, #d97706);
}
</style>
