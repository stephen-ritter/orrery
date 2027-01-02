<script setup lang="ts">
import { session } from '@/auth/session'
import {
  ArrowLeft,
  Blocks,
  CircleAlert,
  Code,
  Copy,
  LoaderCircle,
  ListTree,
  Lock,
  PlaneTakeoff,
  Redo2,
  Route,
  Save,
  Undo2,
} from 'lucide-vue-next'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { onBeforeRouteLeave, RouterLink, useRouter } from 'vue-router'
import { api } from '@/api/client'
import type { Diagnostic, DocPath, RunRecord } from '@/api/types'
import FirmwarePanel from '@/components/editor/FirmwarePanel.vue'
import Inspector from '@/components/editor/Inspector.vue'
import OutlineTree from '@/components/editor/OutlineTree.vue'
import ProblemsPanel from '@/components/editor/ProblemsPanel.vue'
import RunDialog from '@/components/editor/RunDialog.vue'
import TomlEditor from '@/components/editor/TomlEditor.vue'
import Modal from '@/components/ui/Modal.vue'
import NewScenarioDialog from '@/components/ui/NewScenarioDialog.vue'
import { getAt } from '@/schema/model'
import { useEditorStore } from '@/stores/editor'
import { useSchemaStore } from '@/stores/schema'
import { useToasts } from '@/stores/toasts'

const props = defineProps<{ library: string; stem: string }>()
const router = useRouter()
const editor = useEditorStore()
const schema = useSchemaStore()
const toasts = useToasts()

const mode = ref<'blocks' | 'toml'>((localStorage.getItem('orrery-console-mode') as 'blocks' | 'toml') ?? 'blocks')
const flying = ref(false)
const duplicating = ref(false)
const scenarioList = ref<Awaited<ReturnType<typeof api.scenarios>>['scenarios']>([])
const tomlEditor = ref<InstanceType<typeof TomlEditor> | null>(null)
const showOutline = ref(false)

const scenarioId = computed(() => `${props.library}/${props.stem}`)
const title = computed(() => {
  const sim = (editor.doc?.simulation ?? {}) as Record<string, unknown>
  return typeof sim.name === 'string' ? sim.name : null
})

async function open(): Promise<void> {
  await Promise.all([schema.load(), editor.load(scenarioId.value)])
}

onMounted(() => void open().catch((err) => toasts.error(err, 'Could not open the scenario')))
watch(scenarioId, () => void open())
watch(
  () => editor.selected,
  () => (showOutline.value = false),
)
watch(mode, (m) => {
  localStorage.setItem('orrery-console-mode', m)
  if (m === 'blocks' && editor.validating) void editor.validateNow()
})

async function save(): Promise<void> {
  if (!editor.dirty || editor.saving) return
  try {
    if (await editor.save()) toasts.success('Saved')
  } catch (err) {
    toasts.error(err, 'Save failed')
  }
}

async function overwrite(): Promise<void> {
  try {
    if (await editor.save(true)) toasts.success('Saved over the file on disk')
  } catch (err) {
    toasts.error(err, 'Save failed')
  }
}

function onKey(event: KeyboardEvent): void {
  const mod = event.ctrlKey || event.metaKey
  if (mod && event.key.toLowerCase() === 's') {
    event.preventDefault()
    void save()
  } else if (mode.value === 'blocks' && mod && event.key.toLowerCase() === 'z' && !isTyping(event)) {
    event.preventDefault()
    if (event.shiftKey) editor.redo()
    else editor.undo()
  }
}

function isTyping(event: KeyboardEvent): boolean {
  const target = event.target as HTMLElement | null
  return !!target && ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName)
}

function beforeUnload(event: BeforeUnloadEvent): void {
  if (editor.dirty) event.preventDefault()
}

onMounted(() => {
  window.addEventListener('keydown', onKey)
  window.addEventListener('beforeunload', beforeUnload)
})
onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKey)
  window.removeEventListener('beforeunload', beforeUnload)
})

onBeforeRouteLeave(() => {
  if (!editor.dirty) return true
  return window.confirm('Leave without saving? Your changes to this scenario are lost.')
})

/** Show a problem where it is: its block in the block view, its line in the TOML view. */
function reveal(d: Diagnostic): void {
  if (mode.value === 'toml' || !d.path) {
    mode.value = 'toml'
    const line = d.line ?? (d.path ? lineFor(d.path) : null)
    if (line) window.setTimeout(() => tomlEditor.value?.revealLine(line), 0)
    return
  }
  editor.select(blockFor(d.path))
}

function lineFor(path: DocPath): number | null {
  for (let depth = path.length; depth >= 0; depth--) {
    const line = editor.lineOf.get(JSON.stringify(path.slice(0, depth)))
    if (line) return line
  }
  return null
}

/** The nearest enclosing block of a path: list items and their objects, not leaf fields. */
function blockFor(path: DocPath): DocPath {
  for (let depth = path.length; depth > 0; depth--) {
    const candidate = path.slice(0, depth)
    const value = getAt(editor.doc, candidate)
    if (value && typeof value === 'object' && !Array.isArray(value)) {
      const node = schema.model?.nodeAt(candidate, editor.doc)
      if (node && !schema.model!.isSimpleObject(node)) return candidate
    }
  }
  return []
}

const planning = ref(false)
/** Save the scenario and open it for planning before launch. */
async function plan(): Promise<void> {
  planning.value = true
  try {
    if (editor.dirty && !(await editor.save())) return
    const draft = await api.openDraft({ scenario_id: scenarioId.value, stem: props.stem, text: editor.text })
    await router.push(`/drafts/${draft.id}`)
  } catch (err) {
    toasts.error(err, 'Could not open the scenario for planning')
  } finally {
    planning.value = false
  }
}

function onStarted(run: RunRecord): void {
  flying.value = false
  void router.push(`/runs/${run.id}`)
}

async function startDuplicate(): Promise<void> {
  scenarioList.value = (await api.scenarios()).scenarios
  duplicating.value = true
}

async function onDuplicated(id: string): Promise<void> {
  duplicating.value = false
  await router.push(`/scenarios/${id}`)
}
</script>

<template>
  <div class="editor">
    <header class="bar">
      <RouterLink to="/scenarios" class="btn btn-ghost btn-icon" aria-label="Back to scenarios"><ArrowLeft /></RouterLink>
      <div class="name">
        <div class="stem">
          <span class="faint">{{ library === 'mine' ? 'My scenarios' : 'Examples' }} /</span>
          <strong class="mono">{{ stem }}.toml</strong>
          <span v-if="!editor.writable && !editor.loading" class="badge"><Lock />read-only</span>
          <span v-else-if="editor.dirty" class="badge badge-warning">unsaved</span>
        </div>
        <div v-if="title" class="title muted">{{ title }}</div>
      </div>

      <div class="status">
        <LoaderCircle v-if="editor.busy" class="spin faint" aria-label="Checking" />
        <span v-else-if="editor.errors.length" class="badge badge-danger">
          <CircleAlert />{{ editor.errors.length }} error{{ editor.errors.length > 1 ? 's' : '' }}
        </span>
        <span v-else-if="editor.report" class="badge badge-success">valid</span>
      </div>

      <button
        v-if="mode === 'blocks'"
        class="btn btn-icon outline-toggle"
        :class="{ 'btn-primary': showOutline }"
        aria-label="Outline"
        :aria-expanded="showOutline"
        @click="showOutline = !showOutline"
      >
        <ListTree />
      </button>
      <div class="segmented" role="tablist" aria-label="Editor view">
        <button role="tab" :aria-selected="mode === 'blocks'" :class="{ on: mode === 'blocks' }" @click="mode = 'blocks'">
          <Blocks />Blocks
        </button>
        <button role="tab" :aria-selected="mode === 'toml'" :class="{ on: mode === 'toml' }" @click="mode = 'toml'">
          <Code />TOML
        </button>
      </div>

      <div class="actions">
        <template v-if="mode === 'blocks' && editor.writable">
          <button class="btn btn-ghost btn-icon" title="Undo (Ctrl+Z)" aria-label="Undo" :disabled="!editor.past.length" @click="editor.undo()">
            <Undo2 />
          </button>
          <button class="btn btn-ghost btn-icon" title="Redo (Ctrl+Shift+Z)" aria-label="Redo" :disabled="!editor.future.length" @click="editor.redo()">
            <Redo2 />
          </button>
        </template>
        <button v-if="!editor.writable" class="btn" @click="startDuplicate"><Copy />Duplicate to edit</button>
        <button v-else class="btn" :disabled="!editor.dirty || editor.saving" title="Save (Ctrl+S)" @click="save">
          <Save />Save
        </button>
        <button
          v-if="session.can('instructor')"
          class="btn"
          :disabled="editor.loading || !!editor.loadError || planning"
          title="Plan routes and burns from the scenario's start, before anything flies"
          @click="plan"
        >
          <LoaderCircle v-if="planning" class="spin" /><Route v-else />{{ editor.dirty ? 'Save and plan' : 'Plan before launch' }}
        </button>
        <button v-if="session.can('instructor')" class="btn btn-primary" :disabled="editor.loading || !!editor.loadError" @click="flying = true">
          <PlaneTakeoff />Fly
        </button>
      </div>
    </header>

    <div v-if="editor.loadError" class="empty">
      <CircleAlert />{{ editor.loadError }}
      <RouterLink to="/scenarios" class="btn">Back to scenarios</RouterLink>
    </div>
    <div v-else-if="editor.loading || !schema.model" class="empty"><LoaderCircle class="spin" />Loading…</div>

    <div v-else class="workspace" :class="[mode, { 'outline-open': showOutline }]">
      <template v-if="mode === 'blocks'">
        <aside class="outline-pane">
          <OutlineTree />
        </aside>
        <main class="center">
          <div v-if="editor.syntaxError" class="syntax">
            <CircleAlert />
            <span>
              The TOML does not parse (line {{ editor.syntaxError.line }}): {{ editor.syntaxError.message }}.
              Blocks show the last version that parsed; fix the text to edit them.
            </span>
            <button class="btn btn-sm" @click="mode = 'toml'">Open TOML</button>
          </div>
          <Inspector :class="{ frozen: !!editor.syntaxError }" />
        </main>
      </template>
      <main v-else class="center">
        <TomlEditor
          ref="tomlEditor"
          :model-value="editor.text"
          :diagnostics="editor.report?.diagnostics ?? []"
          :readonly="!editor.writable"
          @update:model-value="editor.setText"
        />
      </main>
      <aside class="side">
        <ProblemsPanel @reveal="reveal" />
        <FirmwarePanel
          :plan="editor.plan"
          :loading="editor.planning"
          :error="editor.planError"
          :stale="editor.planStale"
          @refresh="editor.refreshPlan()"
        />
      </aside>
    </div>

    <RunDialog :open="flying" @close="flying = false" @started="onStarted" />
    <NewScenarioDialog
      :open="duplicating"
      :scenarios="scenarioList"
      :source="scenarioId"
      @close="duplicating = false"
      @created="onDuplicated"
    />
    <Modal :open="editor.conflict" title="The file changed on disk" @close="editor.conflict = false">
      <p>
        <code>{{ stem }}.toml</code> was changed by something else since you opened it. Reload to take the
        version on disk and lose your edits, or overwrite it with yours.
      </p>
      <template #footer>
        <button class="btn" @click="editor.reloadFromDisk()">Reload from disk</button>
        <button class="btn btn-danger" @click="overwrite">Overwrite</button>
      </template>
    </Modal>
  </div>
</template>

<style scoped>
.editor {
  display: flex;
  flex-direction: column;
  height: 100%;
}
.bar {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  height: 60px;
  padding: 0 var(--space-4);
  border-bottom: 1px solid var(--border);
  background: var(--bg-elevated);
}
.name {
  min-width: 0;
}
.stem {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  white-space: nowrap;
}
.title {
  font-size: 12px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.status {
  display: flex;
  align-items: center;
  margin-left: var(--space-2);
}
.status svg {
  width: 16px;
  height: 16px;
}
.segmented {
  display: inline-flex;
  margin-left: auto;
  padding: 3px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--surface);
}
.segmented button {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 28px;
  padding: 0 var(--space-3);
  border: none;
  border-radius: var(--radius-sm);
  background: none;
  color: var(--text-muted);
  font: inherit;
  font-weight: 500;
  cursor: pointer;
}
.segmented button svg {
  width: 15px;
  height: 15px;
}
.segmented button.on {
  background: var(--accent-soft);
  color: var(--accent-strong);
}
.actions {
  display: flex;
  gap: var(--space-2);
}
.workspace {
  flex: 1;
  min-height: 0;
  display: grid;
}
.workspace.blocks {
  grid-template-columns: 270px minmax(0, 1fr) 330px;
}
.workspace.toml {
  grid-template-columns: minmax(0, 1fr) 330px;
}
.outline-pane {
  border-right: 1px solid var(--border);
  background: var(--bg-elevated);
  min-height: 0;
}
.center {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
}
.center > :last-child {
  flex: 1;
  min-height: 0;
}
.side {
  display: flex;
  flex-direction: column;
  gap: var(--space-6);
  padding: var(--space-4);
  border-left: 1px solid var(--border);
  background: var(--bg-elevated);
  overflow: auto;
}
.syntax {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  padding: var(--space-2) var(--space-4);
  background: var(--danger-soft);
  color: var(--danger);
  font-size: 13px;
}
.syntax svg {
  width: 16px;
  height: 16px;
  flex: none;
}
.syntax span {
  flex: 1;
}
.frozen {
  pointer-events: none;
  opacity: 0.6;
}
@media (max-width: 1200px) {
  .workspace.blocks {
    grid-template-columns: 230px minmax(0, 1fr);
  }
  .workspace.toml {
    grid-template-columns: minmax(0, 1fr);
  }
  .side {
    display: none;
  }
}
.outline-toggle {
  display: none;
}
@media (max-width: 760px) {
  .bar {
    height: auto;
    flex-wrap: wrap;
    gap: var(--space-2);
    padding: var(--space-2) var(--space-3);
  }
  .name {
    flex: 1 1 calc(100% - 52px);
    overflow: hidden;
  }
  .stem {
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .title {
    display: none;
  }
  .segmented {
    margin-left: 0;
  }
  .actions {
    margin-left: auto;
  }
  .outline-toggle {
    display: inline-flex;
  }
  .workspace.blocks,
  .workspace.toml {
    display: block;
    position: relative;
    overflow: auto;
  }
  .outline-pane {
    display: none;
  }
  .outline-open .outline-pane {
    display: block;
    position: absolute;
    inset: 0;
    z-index: 5;
    overflow: auto;
    border-right: none;
  }
  .center {
    min-height: 65vh;
  }
  .workspace.toml .center {
    height: 70vh;
  }
  .side {
    display: flex;
    border-left: none;
    border-top: 1px solid var(--border);
  }
}
</style>
