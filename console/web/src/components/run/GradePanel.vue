<script setup lang="ts">
import { CircleAlert, ClipboardCheck, LoaderCircle } from 'lucide-vue-next'
import { ref, watch } from 'vue'
import { api } from '@/api/client'
import type { FlightGrade } from '@/api/types'
import { formatDecided, formatMeasured, gradeTone, objectiveTone } from './grade'

const props = defineProps<{ flight: string; load?: () => Promise<FlightGrade> }>()
const grade = ref<FlightGrade | null>(null)
const error = ref<string | null>(null)

async function load(): Promise<void> {
  grade.value = null
  error.value = null
  try {
    grade.value = await (props.load ? props.load() : api.flightGrade(props.flight))
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  }
}
watch(() => props.flight, load, { immediate: true })
</script>

<template>
  <div class="grade">
    <div class="panel-title"><ClipboardCheck />Grade</div>
    <p v-if="error" class="faint"><CircleAlert />{{ error }}</p>
    <p v-else-if="!grade" class="faint"><LoaderCircle class="spin" />Grading…</p>
    <p v-else-if="grade.error" class="faint"><CircleAlert />Not graded: {{ grade.error }}</p>
    <p v-else-if="!grade.objectives.length" class="faint">This scenario declares no <code>[[objectives]]</code>.</p>
    <template v-else>
      <div class="headline">
        <span class="badge" :class="gradeTone(grade.passed)" data-test="grade-outcome">
          {{ grade.passed ? 'passed' : 'failed' }}
        </span>
        <span class="mono">{{ grade.met }}/{{ grade.total }} objectives met</span>
        <span v-if="grade.score !== null" class="faint mono">score {{ grade.score }}%</span>
      </div>
      <table class="table objectives">
        <thead>
          <tr>
            <th>Result</th>
            <th>Objective</th>
            <th>Measured</th>
            <th>Target</th>
            <th>Decided</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="o in grade.objectives" :key="o.id" :data-test="`objective-${o.id}`">
            <td>
              <span class="badge" :class="objectiveTone(o.status)">{{ o.status }}</span>
            </td>
            <td>
              <div>
                {{ o.description }}
                <span v-if="o.required" class="badge badge-accent">required</span>
              </div>
              <div class="faint small mono">{{ o.id }} · {{ o.vehicle }} · weight {{ o.weight }}</div>
              <ul v-if="o.evidence.length" class="evidence faint small mono">
                <li v-for="(line, i) in o.evidence" :key="i">{{ line }}</li>
              </ul>
            </td>
            <td class="mono">{{ formatMeasured(o) }}</td>
            <td class="mono">{{ o.target }}</td>
            <td class="mono faint">{{ formatDecided(o) }}</td>
          </tr>
        </tbody>
      </table>
    </template>
  </div>
</template>

<style scoped>
.grade {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
}
.headline {
  display: flex;
  align-items: center;
  gap: var(--space-3);
}
.objectives td {
  vertical-align: top;
}
.evidence {
  margin: var(--space-1) 0 0;
  padding-left: var(--space-4);
}
.small {
  font-size: 11px;
}
</style>
