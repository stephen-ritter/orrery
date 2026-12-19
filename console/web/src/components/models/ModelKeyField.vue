<script setup lang="ts">
import { Upload } from 'lucide-vue-next'
import { computed, onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'
import type { ModelEntry } from '@/api/types'
import { session } from '@/auth/session'
import { useModelsStore } from '@/stores/models'
import ModelPreview from './ModelPreview.vue'
import UploadModelDialog from './UploadModelDialog.vue'

const props = defineProps<{ value: unknown; inputId: string; readonly?: boolean }>()
const emit = defineEmits<{ commit: [value: string] }>()

const models = useModelsStore()
const uploading = ref(false)
onMounted(() => void models.ensure())

const key = computed(() => (typeof props.value === 'string' ? props.value : ''))
const chosen = computed(() => (key.value ? (models.find(key.value) ?? null) : null))
const missing = computed(() => models.loaded && !models.error && !!key.value && !chosen.value)
const groups = computed(() =>
  (
    [
      ['mine', 'My models'],
      ['examples', 'Examples'],
      ['builtin', 'Drawn by scryer'],
    ] as const
  )
    .map(([library, label]) => ({ label, items: models.models.filter((m) => m.library === library) }))
    .filter((g) => g.items.length),
)

function size(model: ModelEntry): string {
  const s = model.summary.size_m
  return s ? `${s.map((v) => v.toFixed(2)).join(' × ')} m` : ''
}

function uploaded(model: ModelEntry): void {
  emit('commit', model.name)
}
</script>

<template>
  <div class="model-key">
    <div class="row">
      <select
        :id="inputId"
        class="select"
        :class="{ invalid: missing }"
        :disabled="readonly"
        :value="key"
        @change="(e) => emit('commit', (e.target as HTMLSelectElement).value)"
      >
        <option value="" disabled>{{ models.loaded ? 'choose a model…' : 'loading models…' }}</option>
        <option v-if="missing" :value="key">{{ key }} (not in the model store)</option>
        <optgroup v-for="g in groups" :key="g.label" :label="g.label">
          <option v-for="m in g.items" :key="m.name" :value="m.name">{{ m.name }}</option>
        </optgroup>
      </select>
      <button
        v-if="!readonly && session.can('author')"
        class="btn btn-sm"
        title="Upload an OBJ with its MTL and textures"
        @click="uploading = true"
      >
        <Upload />Upload
      </button>
    </div>
    <p v-if="missing" class="issue">
      No model named {{ key }} in the model store; a run naming it is refused. Upload it, or pick one.
    </p>
    <p v-else-if="models.error" class="issue">The model store does not answer: {{ models.error }}</p>
    <template v-if="chosen">
      <ModelPreview :model="chosen" height="220px" />
      <p class="facts">
        <span v-if="size(chosen)">{{ size(chosen) }}</span>
        <span v-if="chosen.summary.triangles">{{ chosen.summary.triangles.toLocaleString() }} triangles</span>
        <span>{{ chosen.library === 'mine' ? 'uploaded' : chosen.library === 'examples' ? 'example' : 'scryer' }}</span>
        <RouterLink :to="{ path: '/models', query: { model: chosen.name } }">Model store</RouterLink>
      </p>
      <p v-for="(w, i) in chosen.warnings ?? []" :key="i" class="warning">{{ w }}</p>
    </template>
    <UploadModelDialog :open="uploading" @close="uploading = false" @uploaded="uploaded" />
  </div>
</template>

<style scoped>
.model-key {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.row {
  display: flex;
  gap: 6px;
}
.row .select {
  flex: 1;
  min-width: 0;
}
.facts {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-3);
  margin: 0;
  font-size: 12px;
  color: var(--text-faint);
}
.issue,
.warning {
  margin: 0;
  font-size: 12px;
}
.issue {
  color: var(--danger);
}
.warning {
  color: var(--warning, #d97706);
}
</style>
