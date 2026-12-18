<script setup lang="ts">
/** The run's crew: who flies it, and which spacecraft each of them sees. */
import { Users } from 'lucide-vue-next'
import { computed, ref, watch } from 'vue'
import { api } from '@/api/client'
import type { RunRecord } from '@/api/types'
import { formatCrew, parseCrew } from '@/components/run/crew'
import { useToasts } from '@/stores/toasts'

const props = defineProps<{ run: RunRecord }>()
const emit = defineEmits<{ updated: [run: RunRecord] }>()
const toasts = useToasts()

const text = ref(formatCrew(props.run.crew))
const busy = ref(false)
const saved = computed(() => formatCrew(props.run.crew))
const parsed = computed(() => parseCrew(text.value, props.run.vehicles))
watch(saved, (next) => (text.value = next))

async function save(): Promise<void> {
  if (parsed.value.error) return
  busy.value = true
  try {
    const next = await api.setCrew(props.run.id, parsed.value.crew)
    emit('updated', next)
    toasts.info(Object.keys(next.crew ?? {}).length ? `Crew: ${formatCrew(next.crew)}` : 'No crew')
  } catch (err) {
    toasts.error(err, 'Crew not saved')
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="crew">
    <div class="panel-title"><Users />Crew</div>
    <form class="row" @submit.prevent="save">
      <input
        v-model="text"
        class="input mono"
        :class="{ invalid: parsed.error }"
        aria-label="Crew: sign-in names, name:vehicle,vehicle to limit spacecraft"
        placeholder="nobody: trainees see no run"
      />
      <button class="btn" type="submit" :disabled="busy || !!parsed.error || text.trim() === saved">Save</button>
    </form>
    <p class="hint faint">
      <template v-if="parsed.error">{{ parsed.error }}.</template>
      <template v-else>
        Sign-in names; <code>name:{{ run.vehicles[0] ?? 'chief' }}</code> limits one to a spacecraft. Crew see this
        run's objectives, status and result.
      </template>
    </p>
  </div>
</template>

<style scoped>
.crew {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
}
.row {
  display: flex;
  gap: var(--space-2);
}
.row .input {
  flex: 1;
  min-width: 0;
}
.hint {
  margin: 0;
  font-size: 12px;
}
</style>
