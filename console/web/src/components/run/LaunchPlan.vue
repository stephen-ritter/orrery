<script setup lang="ts">
/** Where the plan a run was launched with stands. */
import { CircleAlert, LoaderCircle, Route } from 'lucide-vue-next'
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import type { RunRecord } from '@/api/types'
import { launchPlanText } from './launchPlan'

const props = defineProps<{ run: RunRecord }>()
const plan = computed(() => props.run.plan ?? null)
const link = computed(() => ({
  path: `/runs/${encodeURIComponent(props.run.id)}/plan`,
  query: plan.value?.id ? { plan: plan.value.id } : {},
}))
</script>

<template>
  <p v-if="plan" class="launch-plan" :class="{ bad: plan.state === 'failed' }" role="status">
    <LoaderCircle v-if="plan.state === 'working'" class="spin" />
    <CircleAlert v-else-if="plan.state === 'failed'" />
    <Route v-else />
    <span>{{ launchPlanText(plan) }}</span>
    <RouterLink v-if="plan.id" :to="link">Open the planner</RouterLink>
  </p>
</template>

<style scoped>
.launch-plan {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2);
  margin: 0;
  font-size: 13px;
}
.launch-plan svg {
  flex: none;
  width: 16px;
  height: 16px;
}
.bad {
  color: var(--danger);
}
</style>
