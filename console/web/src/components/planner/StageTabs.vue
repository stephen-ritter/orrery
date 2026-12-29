<script setup lang="ts" generic="T extends string">
/** Which view of the plan fills the page. */
defineProps<{ stages: { value: T; label: string }[] }>()
const shown = defineModel<T>({ required: true })
</script>

<template>
  <div class="tabs" role="tablist" aria-label="Shown">
    <button v-for="s in stages" :key="s.value" role="tab" :aria-selected="shown === s.value" @click="shown = s.value">
      {{ s.label }}
    </button>
  </div>
</template>
