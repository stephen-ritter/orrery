<script setup lang="ts">
// What to know of a plan before its burns are flown.
import { computed } from 'vue'
import type { Prediction } from '@/api/types'
import { navigationLines } from '@/globe/route'

const props = defineProps<{ plan: Prediction | null }>()
const route = computed(() => props.plan?.summary?.route ?? null)
/** The goals that the ground's navigation is too coarse for. */
const coarse = computed(() => (route.value ? navigationLines(route.value) : []))
</script>

<template>
  <p v-for="line in coarse" :key="line" class="warn">{{ line }}</p>
  <p v-if="route?.corrections?.length">
    Legs with corrections have their burns sized when they are due, from what the ground knows then, so they will
    differ from the plan's. Each is held to the approach rules and to a limit on how far it may differ.
  </p>
  <p v-if="route?.stages.some((s) => s > 0)">Burns after a go/no-go are sent only once you call a go at that hold.</p>
  <p v-if="route && !route.met" class="error-text">This route does not meet every goal in its copy.</p>
  <p v-if="plan?.summary?.safety?.violations.length" class="error-text">This plan breaks the approach rules in its copy.</p>
</template>

<style scoped>
.warn {
  color: var(--warning);
}
.error-text {
  color: var(--danger);
}
</style>
