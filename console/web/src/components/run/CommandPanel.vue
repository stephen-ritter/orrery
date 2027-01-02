<script setup lang="ts">
/** Send a ground command to a spacecraft of a flying run, now or at a later simulated time. */
import { Send } from 'lucide-vue-next'
import { computed, onMounted, ref, watch } from 'vue'
import { api } from '@/api/client'
import type { GroundCommand, RunRecord } from '@/api/types'
import { commandLabel, fieldValue, timed, uplinkCommand, type When } from '@/components/run/instructor'
import WhenPicker from '@/components/run/WhenPicker.vue'
import SelectBox from '@/components/ui/SelectBox.vue'
import { useToasts } from '@/stores/toasts'

const props = defineProps<{ run: RunRecord }>()
const emit = defineEmits<{ applied: [] }>()
const toasts = useToasts()
const busy = ref(false)
const error = ref<string | null>(null)

const known = ref<Record<string, GroundCommand[]>>({})
const vehicle = ref('')
const app = ref('')
const label = ref('')
const typed = ref<Record<string, string>>({})
const when = ref<When>({ mode: 'now', seconds: '' })

onMounted(async () => {
  try {
    known.value = (await api.commands(props.run.id)).vehicles
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  }
})

const vehicles = computed(() => Object.keys(known.value).filter((v) => known.value[v].length))
const apps = computed(() => [...new Set((known.value[vehicle.value] ?? []).map((c) => c.app))].sort())
const commands = computed(() => (known.value[vehicle.value] ?? []).filter((c) => c.app === app.value))
const command = computed(() => commands.value.find((c) => commandLabel(c) === label.value) ?? null)

watch(vehicles, (names) => {
  if (!names.includes(vehicle.value)) vehicle.value = names[0] ?? ''
})
watch(apps, (names) => {
  if (!names.includes(app.value)) app.value = names.includes('fcs') ? 'fcs' : (names[0] ?? '')
})
watch(commands, (list) => {
  if (!list.some((c) => commandLabel(c) === label.value)) label.value = list[0] ? commandLabel(list[0]) : ''
})
watch(command, (next) => {
  typed.value = Object.fromEntries((next?.fields ?? []).map((f) => [f.name, f.states[0] ?? '']))
})

const message = computed(() => {
  if (!command.value) return null
  const uplink = uplinkCommand(vehicle.value, command.value, typed.value)
  return uplink && timed(uplink, when.value)
})
const reached = computed(() => props.run.contact?.[vehicle.value]?.uplink !== false)

async function send(): Promise<void> {
  if (!message.value) return
  busy.value = true
  const what = `${vehicle.value} ${label.value}`
  try {
    const reply = await api.inject(props.run.id, message.value)
    toasts.info(message.value.kind === 'later' ? `${what} set for t=${reply.at} s` : `${what} sent at tick ${reply.tick}`)
    emit('applied')
  } catch (err) {
    toasts.error(err, `${what} failed`)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="commands">
    <div class="panel-title"><Send />Commands</div>
    <p v-if="error" class="faint help">The commands could not be read: {{ error }}</p>
    <p v-else-if="!vehicles.length" class="faint help">
      No spacecraft here takes orrery's commands; send a pack's own from COSMOS.
    </p>
    <template v-else>
      <div class="row">
        <SelectBox v-model="vehicle" :options="vehicles.map((v) => ({ value: v, label: v }))" aria-label="Command spacecraft" />
        <SelectBox v-model="app" :options="apps.map((a) => ({ value: a, label: a }))" aria-label="Command app" />
        <SelectBox
          v-model="label"
          :options="commands.map((c) => ({ value: commandLabel(c), label: commandLabel(c) }))"
          aria-label="Command"
        />
        <WhenPicker v-model="when" />
        <button class="btn" :disabled="busy || !message || run.status !== 'flying'" @click="send">Send</button>
      </div>
      <div v-if="command?.fields.length" class="row">
        <label v-for="field in command.fields" :key="field.name" class="field" :title="field.help">
          <span class="faint">{{ field.name }}</span>
          <SelectBox
            v-if="field.states.length"
            v-model="typed[field.name]"
            :options="field.states.map((s) => ({ value: s, label: s }))"
            :aria-label="field.name"
          />
          <input
            v-else
            v-model="typed[field.name]"
            class="input compact mono"
            :class="{ bad: typed[field.name] && fieldValue(field, typed[field.name]) === null }"
            :placeholder="field.length > 1 ? `${field.length} numbers` : field.type"
            :aria-label="field.name"
          />
        </label>
      </div>
      <p v-if="!reached && when.mode === 'now'" class="faint help">
        {{ vehicle }} is out of contact: a command sent now does not arrive.
      </p>
    </template>
  </div>
</template>

<style scoped>
.commands {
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
.row {
  display: flex;
  align-items: flex-end;
  flex-wrap: wrap;
  gap: var(--space-2);
}
.field {
  display: flex;
  flex-direction: column;
  gap: 2px;
  font-size: 12px;
}
.field .input {
  width: 150px;
}
.bad {
  border-color: var(--danger);
}
.help {
  margin: 0;
  font-size: 12px;
}
.row :deep(.select) {
  width: auto;
  max-width: 320px;
}
</style>
