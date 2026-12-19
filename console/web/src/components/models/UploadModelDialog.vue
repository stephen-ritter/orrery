<script setup lang="ts">
import { LoaderCircle, Upload } from 'lucide-vue-next'
import { computed, ref, watch } from 'vue'
import type { ModelEntry } from '@/api/types'
import Modal from '@/components/ui/Modal.vue'
import { useModelsStore } from '@/stores/models'

const props = defineProps<{ open: boolean; name?: string }>()
const emit = defineEmits<{ close: []; uploaded: [model: ModelEntry] }>()

const NAME = /^[a-z][a-z0-9_-]{0,47}$/
const models = useModelsStore()
const files = ref<File[]>([])
const name = ref('')
const busy = ref(false)
const problems = ref<string[]>([])

watch(
  () => props.open,
  (open) => {
    if (!open) return
    files.value = []
    name.value = props.name ?? ''
    problems.value = []
  },
)

/** The file a model is read from: an OBJ, or a glTF converted to one on upload. */
const sources = computed(() => files.value.filter((f) => /\.(obj|glb|gltf)$/i.test(f.name)))
const taken = computed(() => {
  const found = models.find(name.value)
  return found && !found.writable ? `${name.value} is a built-in model; pick another name` : null
})
const replaces = computed(() => models.find(name.value)?.library === 'mine')
const nameProblem = computed(() => {
  if (!name.value) return null
  if (!NAME.test(name.value)) return "Lower-case letters, digits, '_' and '-', starting with a letter"
  return taken.value
})
const ready = computed(() => sources.value.length === 1 && NAME.test(name.value) && !taken.value && !busy.value)

/** A model name from a file name, as the store's rule allows. */
function nameFrom(file: string): string {
  const stem = file.replace(/\.[^.]*$/, '').toLowerCase().replace(/[^a-z0-9_-]+/g, '_').replace(/^[^a-z]+/, '')
  return stem.slice(0, 48)
}

function choose(event: Event): void {
  const input = event.target as HTMLInputElement
  files.value = [...(input.files ?? [])]
  problems.value = []
  if (!name.value && sources.value.length === 1) name.value = nameFrom(sources.value[0].name)
}

async function submit(): Promise<void> {
  if (!ready.value) return
  busy.value = true
  problems.value = []
  try {
    emit('uploaded', await models.upload(name.value, files.value))
    emit('close')
  } catch (err) {
    problems.value = (err instanceof Error ? err.message : String(err)).split('; ')
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <Modal :open="open" title="Upload a spacecraft model" width="560px" @close="emit('close')">
    <div class="form">
      <label class="label" for="model-files">Files</label>
      <input
        id="model-files"
        type="file"
        multiple
        accept=".obj,.mtl,.png,.jpg,.jpeg,.glb,.gltf,.bin"
        :disabled="busy"
        @change="choose"
      />
      <p class="small faint">
        Choose a <code>.glb</code>, a <code>.gltf</code> with its <code>.bin</code> and images, or an
        <code>.obj</code> with its <code>.mtl</code> and textures. The files sit side by side and name each other by
        file name, not by path. Coordinates are metres in the spacecraft's body axes; a glTF's +Y up becomes body +Z.
        A glTF is converted to OBJ on upload, keeping its colour, metal, roughness, normal and emissive maps.
      </p>
      <ul v-if="files.length" class="files small mono">
        <li v-for="f in files" :key="f.name">{{ f.name }} <span class="faint">{{ (f.size / 1024).toFixed(1) }} KiB</span></li>
      </ul>
      <p v-if="files.length && sources.length !== 1" class="issue">
        A model is one .obj, .glb or .gltf file; {{ sources.length }} chosen.
      </p>

      <label class="label" for="model-name">Name</label>
      <input
        id="model-name"
        v-model.trim="name"
        class="input mono"
        :class="{ invalid: nameProblem }"
        placeholder="my_sat"
        spellcheck="false"
        autocomplete="off"
        :disabled="busy"
      />
      <p v-if="nameProblem" class="issue">{{ nameProblem }}</p>
      <p v-else-if="replaces" class="small faint">
        Replaces your upload named {{ name }}. Flights already flown keep the model they rendered.
      </p>
      <p class="small faint">A scenario names it as <code>model_key = "{{ name || 'my_sat' }}"</code>.</p>

      <div v-if="problems.length" class="problems" role="alert">
        <p class="strong">The model store refused these files:</p>
        <ul>
          <li v-for="(p, i) in problems" :key="i">{{ p }}</li>
        </ul>
      </div>
    </div>
    <template #footer>
      <button class="btn btn-ghost" :disabled="busy" @click="emit('close')">Cancel</button>
      <button class="btn btn-primary" :disabled="!ready" @click="submit">
        <LoaderCircle v-if="busy" class="spin" /><Upload v-else />Upload
      </button>
    </template>
  </Modal>
</template>

<style scoped>
.small {
  font-size: 12px;
  margin: 0;
}
.form {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
}
.form .label {
  margin-top: var(--space-2);
}
.files {
  margin: 0;
  padding-left: var(--space-4);
}
.issue {
  margin: 0;
  font-size: 12px;
  color: var(--danger);
}
.problems {
  border: 1px solid var(--danger);
  border-radius: 6px;
  padding: var(--space-2) var(--space-3);
  font-size: 13px;
}
.problems p {
  margin: 0;
}
.problems ul {
  margin: var(--space-1) 0 0;
  padding-left: var(--space-4);
}
.strong {
  font-weight: 600;
}
</style>
