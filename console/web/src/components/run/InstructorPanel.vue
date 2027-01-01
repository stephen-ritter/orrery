<script setup lang="ts">
/** Inject faults on a flying run's spacecraft components, now or later, and clear them. */
import { Siren, X } from 'lucide-vue-next'
import { computed, ref, watch } from 'vue'
import { api } from '@/api/client'
import type { FaultComponent, RunComponents, RunRecord, TimelineEvent } from '@/api/types'
import { activeFaults, faultCommand, parseValue, timed, type When } from '@/components/run/instructor'
import WhenPicker from '@/components/run/WhenPicker.vue'
import SelectBox from '@/components/ui/SelectBox.vue'
import { useToasts } from '@/stores/toasts'

const props = defineProps<{ run: RunRecord; components: RunComponents | null; events: TimelineEvent[] }>()
const emit = defineEmits<{ applied: [] }>()
const toasts = useToasts()
const busy = ref(false)

const vehicles = computed(() => Object.keys(props.components?.vehicles ?? {}))
const vehicle = ref('')
const componentName = ref('')
const fault = ref('')
const value = ref('')
const app = ref('')
const note = ref('')
const when = ref<When>({ mode: 'now', seconds: '' })

const parts = computed<FaultComponent[]>(() => props.components?.vehicles[vehicle.value] ?? [])
const part = computed(() => parts.value.find((c) => c.name === componentName.value) ?? null)
const spec = computed(() => part.value?.faults.find((f) => f.fault === fault.value) ?? null)
const apps = computed(() => props.components?.apps[vehicle.value] ?? [])
const active = computed(() => activeFaults(props.events))

watch(vehicles, (names) => {
  if (!names.includes(vehicle.value)) vehicle.value = names[0] ?? ''
}, { immediate: true })
watch(parts, (list) => {
  if (!list.some((c) => c.name === componentName.value)) componentName.value = list[0]?.name ?? ''
}, { immediate: true })
watch(part, (next) => {
  if (!next?.faults.some((f) => f.fault === fault.value)) fault.value = next?.faults[0]?.fault ?? ''
}, { immediate: true })
watch(apps, (list) => {
  if (!list.includes(app.value)) app.value = list.find((a) => a !== 'fcs' && a !== 'bsk_link') ?? ''
}, { immediate: true })

const needsValue = computed(() => spec.value?.unit !== null && spec.value?.unit !== undefined)
const parsed = computed(() => (needsValue.value ? parseValue(value.value) : null))
const message = computed(() =>
  timed(
    faultCommand(
      vehicle.value,
      componentName.value,
      fault.value,
      parsed.value,
      fault.value === 'app_kill' ? app.value : null,
    ),
    when.value,
  ),
)
const ready = computed(
  () =>
    !busy.value &&
    message.value !== null &&
    props.run.status === 'flying' &&
    !!spec.value &&
    (!needsValue.value || parsed.value !== null) &&
    (fault.value !== 'app_kill' || !!app.value),
)

async function send(label: string, action: () => Promise<{ tick: number; at?: unknown }>): Promise<void> {
  busy.value = true
  try {
    const reply = await action()
    toasts.info(reply.at === undefined ? `${label} at tick ${reply.tick}` : `${label} set for t=${reply.at} s`)
    emit('applied')
  } catch (err) {
    toasts.error(err, `${label} failed`)
  } finally {
    busy.value = false
  }
}

function inject(): void {
  const command = message.value
  if (!command) return
  void send(`${vehicle.value} ${componentName.value} ${fault.value}`, () => api.inject(props.run.id, command))
}

function clear(target: string, component: string, which?: string): void {
  void send(`${target} ${component} clear`, () =>
    api.inject(props.run.id, { kind: 'clear', vehicle: target, component, ...(which ? { fault: which } : {}) }),
  )
}

function addNote(): void {
  const text = note.value.trim()
  if (!text) return
  void send('note', () => api.inject(props.run.id, { kind: 'note', text })).then(() => (note.value = ''))
}
</script>

<template>
  <div class="instructor">
    <div class="panel-title"><Siren />Faults</div>
    <p v-if="!components" class="faint">Loading the run's components…</p>
    <template v-else>
      <div class="row">
        <SelectBox v-model="vehicle" :options="vehicles.map((v) => ({ value: v, label: v }))" aria-label="Spacecraft" />
        <SelectBox
          v-model="componentName"
          :options="parts.map((c) => ({ value: c.name, label: `${c.name} (${c.kind})` }))"
          aria-label="Component"
        />
        <SelectBox
          v-model="fault"
          :options="(part?.faults ?? []).map((f) => ({ value: f.fault, label: f.fault }))"
          aria-label="Fault"
        />
        <input
          v-if="needsValue"
          v-model="value"
          class="input compact mono value"
          :placeholder="spec?.unit ?? ''"
          aria-label="Fault value"
        />
        <SelectBox
          v-if="fault === 'app_kill'"
          v-model="app"
          :options="apps.map((a) => ({ value: a, label: a }))"
          aria-label="Application"
        />
        <WhenPicker v-model="when" />
        <button class="btn btn-danger" :disabled="!ready" @click="inject">Inject</button>
      </div>
      <p v-if="spec" class="faint help">{{ spec.help }}</p>
      <div v-for="(byComponent, target) in active" :key="target" class="active">
        <span class="mono name">{{ target }}</span>
        <span v-for="(faults, component) in byComponent" :key="component" class="chips">
          <span v-for="f in faults" :key="f" class="badge badge-danger chip">
            {{ component }} {{ f }}
            <button
              class="btn btn-ghost btn-icon tiny"
              :disabled="busy || run.status !== 'flying'"
              :aria-label="`Clear ${component} ${f}`"
              @click="clear(String(target), String(component), f)"
            >
              <X />
            </button>
          </span>
        </span>
      </div>
      <div class="row">
        <input
          v-model="note"
          class="input compact grow"
          placeholder="Note for the timeline"
          aria-label="Note"
          @keydown.enter="addNote"
        />
        <button class="btn" :disabled="busy || !note.trim() || run.status !== 'flying'" @click="addNote">Note</button>
      </div>
    </template>
  </div>
</template>

<style scoped>
.instructor {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
}
.panel-title {
  display: flex;
  align-items: center;
  gap: 6px;
}
.panel-title svg {
  width: 14px;
  height: 14px;
}
.row,
.active,
.chips {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-2);
}
.name {
  min-width: 90px;
}
.value {
  width: 140px;
}
.grow {
  flex: 1;
}
.help {
  margin: 0;
  font-size: 12px;
}
.chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.tiny {
  padding: 0;
  height: 16px;
  width: 16px;
}
.tiny svg {
  width: 12px;
  height: 12px;
}
.row :deep(.select) {
  width: auto;
  max-width: 320px;
}
</style>
