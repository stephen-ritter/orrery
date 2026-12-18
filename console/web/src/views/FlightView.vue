<script setup lang="ts">
import { session } from '@/auth/session'
import { ArrowLeft, CircleAlert, ClipboardList, LoaderCircle, Orbit } from 'lucide-vue-next'
import { computed, onMounted, ref, shallowRef } from 'vue'
import { RouterLink } from 'vue-router'
import { api } from '@/api/client'
import type { FlightRecord, Frame, FrameIndex, LogLine } from '@/api/types'
import CameraGrid, { type CameraTile } from '@/components/run/CameraGrid.vue'
import FrameViewer from '@/components/run/FrameViewer.vue'
import GradePanel from '@/components/run/GradePanel.vue'
import LogView from '@/components/run/LogView.vue'

const props = defineProps<{ name: string }>()
const index = ref<FrameIndex | null>(null)
const record = ref<FlightRecord | null>(null)
const lines = shallowRef<LogLine[]>([])
const error = ref<string | null>(null)
const open = ref<string | null>(null)
const openFrames = ref<Frame[]>([])

async function openCamera(camera: string): Promise<void> {
  open.value = camera
  openFrames.value = []
  try {
    const full = await api.flightFrames(props.name)
    if (open.value === camera) openFrames.value = full.cameras[camera]?.frames ?? []
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  }
}

onMounted(async () => {
  try {
    const [frames, flights, log] = await Promise.all([
      api.flightFrames(props.name, 1),
      api.flights(),
      api.flightLog(props.name),
    ])
    index.value = frames
    record.value = flights.flights.find((f) => f.name === props.name) ?? null
    lines.value = log.text.split('\n').map((line, i) => ({ seq: i, source: 'world', line }))
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err)
  }
})

const tiles = computed<CameraTile[]>(() =>
  Object.entries(index.value?.cameras ?? {}).map(([id, data]) => ({
    id,
    label: `camera ${id}`,
    count: data.count,
    latest: data.frames.at(-1)?.name ?? null,
  })),
)
const urlFor = (frame: string) => api.flightFrameUrl(props.name, frame)
</script>

<template>
  <div class="page flight">
    <div class="page-header">
      <div class="heading">
        <RouterLink to="/runs" class="btn btn-ghost btn-icon" aria-label="Back to runs"><ArrowLeft /></RouterLink>
        <div>
          <h1 class="mono">{{ name }}</h1>
          <p>
            Flight record kept by the control service.
            <template v-if="record?.flight">
              Run status <strong>{{ record.flight.run_status }}</strong>, {{ record.flight.declared_duration || '?' }} s declared.
            </template>
            Frames here are the onboard store, every frame the camera recorded.
          </p>
        </div>
      </div>
      <div v-if="record?.track" class="actions">
        <RouterLink :to="`/flights/${name}/visualize?debrief=1`" class="btn"><ClipboardList />Debrief</RouterLink>
        <RouterLink :to="`/flights/${name}/visualize`" class="btn btn-primary"><Orbit />Visualize</RouterLink>
      </div>
    </div>
    <div v-if="error" class="empty"><CircleAlert />{{ error }}</div>
    <div v-else-if="!index" class="empty"><LoaderCircle class="spin" />Loading…</div>
    <div v-else class="columns">
      <section>
        <GradePanel v-if="session.can('instructor')" :flight="name" />
        <div class="panel-title">Cameras</div>
        <CameraGrid v-if="tiles.length" :cameras="tiles" :url-for="urlFor" @open="openCamera" />
        <p v-else class="faint">This flight recorded no frames.</p>
      </section>
      <LogView :lines="lines" class="logs" />
    </div>
    <FrameViewer
      v-if="open && index"
      :title="`${name} · camera ${open}`"
      :frames="openFrames"
      :url-for="urlFor"
      @close="open = null"
    />
  </div>
</template>

<style scoped>
.heading {
  display: flex;
  gap: var(--space-2);
}
.actions {
  display: flex;
  gap: var(--space-2);
}
.columns {
  display: grid;
  grid-template-columns: minmax(280px, 1fr) minmax(0, 1.4fr);
  gap: var(--space-4);
}
.columns section {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
}
.logs {
  height: calc(100vh - 200px);
}
@media (max-width: 1100px) {
  .columns {
    grid-template-columns: 1fr;
  }
}
</style>
