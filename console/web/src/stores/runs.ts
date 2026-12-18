import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { api } from '@/api/client'
import { openStream, type Stream } from '@/api/stream'
import type { RunRecord, RunStatus } from '@/api/types'

export const TERMINAL: RunStatus[] = ['succeeded', 'failed', 'stopped', 'interrupted']

export function isActive(status: RunStatus): boolean {
  return !TERMINAL.includes(status)
}

/** Every run's record, kept current by the server's update stream. */
export const useRunsStore = defineStore('runs', () => {
  const runs = ref<RunRecord[]>([])
  const loaded = ref(false)
  let source: Stream | null = null

  /** The runs in progress, newest first; several may fly at once. */
  const live = computed(() => runs.value.filter((r) => isActive(r.status)))

  function upsert(record: RunRecord): void {
    const index = runs.value.findIndex((r) => r.id === record.id)
    if (index >= 0) runs.value.splice(index, 1, record)
    else runs.value.unshift(record)
    runs.value.sort((a, b) => (a.id < b.id ? 1 : -1))
  }

  async function refresh(): Promise<void> {
    runs.value = (await api.runs()).runs
    loaded.value = true
  }

  function follow(): void {
    if (source) return
    source = openStream('/api/events', {
      // Reconnecting refetches every record, covering changes missed while disconnected.
      onOpen: () => void refresh().catch(() => undefined),
      handlers: {
        run: (data) => upsert(JSON.parse(data)),
        deleted: (data) => {
          const { id } = JSON.parse(data) as { id: string }
          runs.value = runs.value.filter((r) => r.id !== id)
        },
      },
    })
  }

  return { runs, loaded, live, upsert, refresh, follow }
})
