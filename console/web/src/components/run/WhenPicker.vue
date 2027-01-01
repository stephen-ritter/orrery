<script setup lang="ts">
/** When a command applies: at the next tick, or a number of simulated seconds later. */
import type { When } from '@/components/run/instructor'
import SelectBox from '@/components/ui/SelectBox.vue'

const when = defineModel<When>({ required: true })
const options: { value: When['mode']; label: string }[] = [
  { value: 'now', label: 'now' },
  { value: 'in', label: 'in … s' },
  { value: 'at', label: 'at t = … s' },
]
</script>

<template>
  <SelectBox
    :model-value="when.mode"
    :options="options"
    aria-label="When"
    title="Simulated time; t counts from the start of the run"
    @update:model-value="(mode: When['mode']) => (when = { ...when, mode })"
  />
  <input
    v-if="when.mode !== 'now'"
    :value="when.seconds"
    class="input compact mono seconds"
    placeholder="seconds"
    aria-label="Seconds"
    @input="when = { ...when, seconds: ($event.target as HTMLInputElement).value }"
  />
</template>

<style scoped>
.seconds {
  width: 90px;
}
</style>
