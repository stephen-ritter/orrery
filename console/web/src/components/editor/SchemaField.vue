<script setup lang="ts">
import { Info, RotateCcw } from 'lucide-vue-next'
import { computed, ref, watch } from 'vue'
import type { Diagnostic, DocPath } from '@/api/types'
import ModelKeyField from '@/components/models/ModelKeyField.vue'
import type { FieldInfo } from '@/schema/model'
import { referenceOptions } from '@/schema/references'
import { pathKey, useEditorStore } from '@/stores/editor'
import { useSchemaStore } from '@/stores/schema'
import { useToasts } from '@/stores/toasts'

const props = defineProps<{
  info: FieldInfo
  path: DocPath
  value: unknown
  owner?: string
  readonly?: boolean
}>()

const editor = useEditorStore()
const schema = useSchemaStore()
const toasts = useToasts()

const inputId = computed(() => `f-${props.path.join('-')}`)
const isSet = computed(() => props.value !== undefined)
const issues = computed<Diagnostic[]>(() => editor.issuesByPath.exact.get(pathKey(props.path)) ?? [])
const canReset = computed(
  () => isSet.value && !props.readonly && (props.info.hasDefault || props.info.nullable || !props.info.required),
)
const refs = computed(() => referenceOptions(props.info.key, props.owner, props.path, editor.doc))
/** A spacecraft's `model_key`: picked from the model store, with a preview. */
const isModelKey = computed(() => props.info.key === 'model_key' && props.info.kind === 'string')
const shown = computed(() => (isSet.value ? props.value : props.info.default))
const localError = ref<string | null>(null)

function commit(value: unknown): void {
  localError.value = null
  if (props.readonly) return
  editor.applyOps([{ op: 'set', path: props.path, value }]).catch((err) => toasts.error(err, 'Edit failed'))
}

function reset(): void {
  localError.value = null
  editor.applyOps([{ op: 'remove', path: props.path }]).catch((err) => toasts.error(err, 'Edit failed'))
}

function itemKind(): string {
  const items = props.info.node.items
  if (!items) return 'string'
  const node = schema.model?.unwrap(items).node
  return node ? schema.model!.kindOf(node) : 'string'
}

function formatScalar(v: unknown): string {
  if (v === undefined || v === null) return ''
  if (typeof v === 'number') return formatNumber(v)
  return String(v)
}

/** A default shown as a placeholder: six significant figures are enough to read. */
function formatDefault(v: unknown): string {
  return typeof v === 'number' ? formatNumber(Number(v.toPrecision(6))) : formatScalar(v)
}

function formatNumber(v: number): string {
  if (v !== 0 && (Math.abs(v) >= 1e6 || Math.abs(v) < 1e-3)) return v.toExponential().replace('e+', 'e')
  return String(v)
}

function parseNumber(raw: string, integer: boolean): number | Error {
  const text = raw.trim().replace(/_/g, '')
  const n = Number(text)
  if (!text || !Number.isFinite(n)) return new Error('Enter a number')
  if (integer && !Number.isInteger(n)) return new Error('Enter a whole number')
  return n
}

/** Check a number against the schema's bounds; returns a message or null. */
function bounds(n: number): string | null {
  const node = props.info.node
  if (node.minimum !== undefined && n < node.minimum) return `At least ${node.minimum}`
  if (node.exclusiveMinimum !== undefined && n <= node.exclusiveMinimum)
    return `Greater than ${node.exclusiveMinimum}`
  if (node.maximum !== undefined && n > node.maximum) return `At most ${node.maximum}`
  if (node.exclusiveMaximum !== undefined && n >= node.exclusiveMaximum)
    return `Less than ${node.exclusiveMaximum}`
  return null
}

// ---- scalar text (number, integer, string) -------------------------------------------

const draft = ref('')
watch(
  () => props.value,
  (v) => {
    draft.value = isSet.value ? formatScalar(v) : ''
    localError.value = null
  },
  { immediate: true },
)

function commitScalar(): void {
  const raw = draft.value
  if (raw.trim() === '') {
    if (isSet.value && canReset.value) reset()
    else if (isSet.value) draft.value = formatScalar(props.value)
    return
  }
  if (props.info.kind === 'string') {
    if (raw !== props.value) commit(raw)
    return
  }
  const n = parseNumber(raw, props.info.kind === 'integer')
  if (n instanceof Error) {
    localError.value = n.message
    return
  }
  const outOfBounds = bounds(n)
  if (outOfBounds) {
    localError.value = outOfBounds
    return
  }
  if (n !== props.value) commit(n)
}

// ---- tuples ----------------------------------------------------------------------------

const tupleDraft = ref<string[]>([])
const tupleLength = computed(() => props.info.node.prefixItems?.length ?? 0)
const tupleLabels = computed(() => {
  if (props.info.key === 'resolution') return ['w', 'h']
  return tupleLength.value === 3 ? ['x', 'y', 'z'] : Array.from({ length: tupleLength.value }, (_, i) => `${i}`)
})
watch(
  () => shown.value,
  (v) => {
    const list = Array.isArray(v) ? v : []
    tupleDraft.value = Array.from({ length: tupleLength.value }, (_, i) =>
      isSet.value ? formatScalar(list[i]) : '',
    )
  },
  { immediate: true },
)

function commitTuple(): void {
  if (tupleDraft.value.every((d) => d.trim() === '')) {
    if (isSet.value && canReset.value) reset()
    return
  }
  const items = props.info.node.prefixItems ?? []
  const defaults = Array.isArray(props.info.default) ? props.info.default : []
  const out: number[] = []
  for (let i = 0; i < items.length; i++) {
    const raw = tupleDraft.value[i] ?? ''
    const kind = schema.model?.kindOf(schema.model.unwrap(items[i]).node)
    const fallback = defaults[i]
    if (raw.trim() === '' && typeof fallback === 'number') {
      out.push(fallback)
      continue
    }
    const n = parseNumber(raw, kind === 'integer')
    if (n instanceof Error) {
      localError.value = `${tupleLabels.value[i]}: ${n.message.toLowerCase()}`
      return
    }
    out.push(n)
  }
  if (JSON.stringify(out) !== JSON.stringify(props.value)) commit(out)
  else localError.value = null
}

// ---- scalar arrays ---------------------------------------------------------------------

const listDraft = ref('')
watch(
  () => props.value,
  (v) => (listDraft.value = Array.isArray(v) ? v.map(formatScalar).join(', ') : ''),
  { immediate: true },
)

function commitList(): void {
  const raw = listDraft.value.trim()
  if (!raw) {
    if (isSet.value && canReset.value) reset()
    else if (isSet.value) commit([])
    return
  }
  const kind = itemKind()
  const parts = raw.split(',').map((p) => p.trim()).filter(Boolean)
  if (kind === 'number' || kind === 'integer') {
    const out: number[] = []
    for (const part of parts) {
      const n = parseNumber(part, kind === 'integer')
      if (n instanceof Error) {
        localError.value = `${part}: ${n.message.toLowerCase()}`
        return
      }
      out.push(n)
    }
    commit(out)
  } else {
    commit(parts)
  }
}

function toggleRef(name: string): void {
  const current = Array.isArray(props.value) ? (props.value as string[]) : []
  commit(current.includes(name) ? current.filter((n) => n !== name) : [...current, name])
}

// ---- open maps (params) ------------------------------------------------------------------

const mapDraft = ref('')
watch(
  () => props.value,
  (v) => {
    if (props.info.kind === 'unknown') mapDraft.value = v === undefined || v === null ? '' : JSON.stringify(v)
    else mapDraft.value = v && typeof v === 'object' && Object.keys(v).length ? JSON.stringify(v, null, 2) : ''
  },
  { immediate: true },
)

function commitMap(): void {
  const raw = mapDraft.value.trim()
  if (!raw) {
    if (isSet.value) reset()
    return
  }
  try {
    const parsed: unknown = JSON.parse(raw)
    const free = props.info.kind === 'unknown'
    if (!free && (!parsed || typeof parsed !== 'object' || Array.isArray(parsed))) throw new Error('not an object')
    if (JSON.stringify(parsed) !== JSON.stringify(props.value)) commit(parsed)
    else localError.value = null
  } catch {
    localError.value =
      props.info.kind === 'unknown' ? 'Enter a JSON value, e.g. [1, 2, 3] or {"key": 1.0}' : 'Enter a JSON object, e.g. {"key": 1.0}'
  }
}

const placeholder = computed(() => {
  const d = props.info.default
  if (d === undefined || d === null) return props.info.required ? 'required' : 'not set'
  if (Array.isArray(d)) return d.map(formatDefault).join(', ')
  if (typeof d === 'object') return ''
  return `default ${formatDefault(d)}`
})

function enumValue(v: unknown): string {
  return v === undefined ? '' : JSON.stringify(v)
}
</script>

<template>
  <div class="field" :class="{ unset: !isSet, wide: info.kind === 'map' || info.kind === 'array' || isModelKey }">
    <div class="field-head">
      <label :for="inputId" class="label" :title="info.key">
        {{ info.label }}<span v-if="info.required" class="req" aria-label="required">*</span>
      </label>
      <span v-if="info.doc" class="doc" :title="info.doc"><Info /></span>
      <button
        v-if="canReset"
        class="reset"
        :title="info.hasDefault ? 'Reset to default' : 'Remove'"
        :aria-label="`Reset ${info.label}`"
        @click="reset"
      >
        <RotateCcw />
      </button>
    </div>

    <!-- boolean -->
    <div v-if="info.kind === 'boolean'" class="bool">
      <button
        :id="inputId"
        class="switch"
        role="switch"
        :aria-checked="!!shown"
        :disabled="readonly"
        @click="commit(!shown)"
      />
      <span class="faint">{{ isSet ? (shown ? 'on' : 'off') : `default ${shown ? 'on' : 'off'}` }}</span>
    </div>

    <!-- enum -->
    <select
      v-else-if="info.kind === 'enum'"
      :id="inputId"
      class="select"
      :disabled="readonly || info.options.length < 2"
      :value="enumValue(value)"
      @change="(e) => commit(JSON.parse((e.target as HTMLSelectElement).value))"
    >
      <option v-if="!isSet" value="" disabled>{{ placeholder }}</option>
      <option v-for="o in info.options" :key="o.label" :value="enumValue(o.value)">{{ o.label }}</option>
    </select>

    <!-- spacecraft model from the model store -->
    <ModelKeyField v-else-if="isModelKey" :value="value" :input-id="inputId" :readonly="readonly" @commit="commit" />

    <!-- reference to another block -->
    <select
      v-else-if="info.kind === 'string' && refs"
      :id="inputId"
      class="select"
      :class="{ invalid: issues.length }"
      :disabled="readonly"
      :value="value ?? ''"
      @change="(e) => commit((e.target as HTMLSelectElement).value)"
    >
      <option value="" disabled>{{ refs.length ? 'choose…' : 'nothing to choose yet' }}</option>
      <option v-if="isSet && !refs.includes(String(value))" :value="String(value)">{{ value }} (missing)</option>
      <option v-for="name in refs" :key="name" :value="name">{{ name }}</option>
    </select>

    <!-- number, integer, string -->
    <div v-else-if="['number', 'integer', 'string'].includes(info.kind)" class="with-unit">
      <input
        :id="inputId"
        v-model="draft"
        class="input"
        :class="{ invalid: localError || issues.length, mono: info.kind !== 'string' }"
        :inputmode="info.kind === 'string' ? 'text' : 'decimal'"
        :placeholder="placeholder"
        :readonly="readonly"
        spellcheck="false"
        autocomplete="off"
        @blur="commitScalar"
        @keydown.enter.prevent="commitScalar"
        @keydown.esc="draft = isSet ? formatScalar(value) : ''"
      />
      <span v-if="info.unit" class="unit">{{ info.unit }}</span>
    </div>

    <!-- fixed-length vector -->
    <div v-else-if="info.kind === 'tuple'" class="tuple">
      <div v-for="(label, i) in tupleLabels" :key="i" class="tuple-cell">
        <span class="axis">{{ label }}</span>
        <input
          :id="i === 0 ? inputId : undefined"
          v-model="tupleDraft[i]"
          class="input mono"
          :class="{ invalid: localError || issues.length }"
          inputmode="decimal"
          :placeholder="Array.isArray(info.default) ? formatDefault(info.default[i]) : ''"
          :readonly="readonly"
          :aria-label="`${info.label} ${label}`"
          @blur="commitTuple"
          @keydown.enter.prevent="commitTuple"
        />
      </div>
      <span v-if="info.unit" class="unit static">{{ info.unit }}</span>
    </div>

    <!-- list of references -->
    <div v-else-if="info.kind === 'array' && refs" class="chips">
      <button
        v-for="name in refs"
        :key="name"
        class="chip"
        :class="{ on: Array.isArray(value) && (value as string[]).includes(name) }"
        :disabled="readonly"
        @click="toggleRef(name)"
      >
        {{ name }}
      </button>
      <span v-if="!refs.length" class="faint">nothing to choose yet</span>
    </div>

    <!-- free list -->
    <input
      v-else-if="info.kind === 'array'"
      :id="inputId"
      v-model="listDraft"
      class="input mono"
      :class="{ invalid: localError || issues.length }"
      :placeholder="placeholder || 'comma-separated'"
      :readonly="readonly"
      spellcheck="false"
      @blur="commitList"
      @keydown.enter.prevent="commitList"
    />

    <!-- open map -->
    <textarea
      v-else-if="info.kind === 'map'"
      :id="inputId"
      v-model="mapDraft"
      class="textarea"
      rows="3"
      :class="{ invalid: localError || issues.length }"
      placeholder="{ } — passed to the Basilisk module, checked when the simulation builds"
      :readonly="readonly"
      spellcheck="false"
      @blur="commitMap"
    />

    <!-- any JSON value: fields whose schema accepts several shapes -->
    <input
      v-else
      :id="inputId"
      v-model="mapDraft"
      class="input mono"
      :class="{ invalid: localError || issues.length }"
      :placeholder="isSet ? '' : 'JSON value'"
      :readonly="readonly"
      spellcheck="false"
      @blur="commitMap"
      @keydown.enter.prevent="commitMap"
    />

    <p v-if="localError" class="issue">{{ localError }}</p>
    <p v-for="(d, i) in issues" :key="i" class="issue">{{ d.message }}</p>
  </div>
</template>

<style scoped>
.field {
  min-width: 0;
}
.field.wide {
  grid-column: 1 / -1;
}
.field-head {
  display: flex;
  align-items: center;
  gap: 4px;
  min-height: 20px;
}
.field-head .label {
  margin: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.req {
  color: var(--danger);
  margin-left: 2px;
}
.doc,
.reset {
  display: inline-flex;
  color: var(--text-faint);
}
.doc svg,
.reset svg {
  width: 13px;
  height: 13px;
}
.doc {
  cursor: help;
}
.reset {
  margin-left: auto;
  padding: 2px;
  border: none;
  background: none;
  cursor: pointer;
  border-radius: 4px;
}
.reset:hover {
  color: var(--text);
  background: var(--surface-hover);
}
.field-head + * {
  margin-top: 4px;
}
.with-unit {
  position: relative;
}
.with-unit .input {
  padding-right: 52px;
}
.unit {
  position: absolute;
  right: 10px;
  top: 7px;
  font-size: 12px;
  color: var(--text-faint);
  font-family: var(--font-mono);
  pointer-events: none;
}
.unit.static {
  position: static;
  align-self: center;
}
.tuple {
  display: flex;
  gap: 6px;
}
.tuple-cell {
  position: relative;
  flex: 1;
  min-width: 0;
}
.tuple-cell .input {
  padding-left: 22px;
  font-size: 12.5px;
}
.axis {
  position: absolute;
  left: 8px;
  top: 7px;
  font-size: 11px;
  color: var(--text-faint);
  pointer-events: none;
}
.bool {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  height: 32px;
}
.chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  min-height: 32px;
  align-items: center;
}
.chip {
  height: 26px;
  padding: 0 10px;
  border-radius: 999px;
  border: 1px solid var(--border-strong);
  background: transparent;
  color: var(--text-muted);
  font: inherit;
  font-size: 12.5px;
  cursor: pointer;
}
.chip.on {
  background: var(--accent-soft);
  border-color: var(--accent);
  color: var(--accent-strong);
}
.unset .input::placeholder {
  color: var(--text-faint);
}
.issue {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--danger);
}
</style>
