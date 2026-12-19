import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { api } from '@/api/client'
import type { ModelEntry } from '@/api/types'

/** The model store's listing, shared by the Models page and every `model_key` field. */
export const useModelsStore = defineStore('models', () => {
  const models = ref<ModelEntry[]>([])
  const loaded = ref(false)
  const error = ref<string | null>(null)
  let loading: Promise<void> | null = null

  const byName = computed(() => new Map(models.value.map((m) => [m.name, m])))

  async function refresh(): Promise<void> {
    try {
      models.value = (await api.models()).models
      error.value = null
    } catch (err) {
      error.value = err instanceof Error ? err.message : String(err)
    } finally {
      loaded.value = true
    }
  }

  /** Load the listing once; later callers share the first load. */
  function ensure(): Promise<void> {
    loading ??= refresh()
    return loading
  }

  async function upload(name: string, files: File[]): Promise<ModelEntry> {
    const stored = await api.uploadModel(name, files)
    await refresh()
    return stored
  }

  async function remove(name: string): Promise<void> {
    await api.deleteModel(name)
    await refresh()
  }

  /** The model a key names, matched as scryer matches it: lower-cased. */
  function find(key: string): ModelEntry | undefined {
    return byName.value.get(key.toLowerCase())
  }

  return { models, loaded, error, refresh, ensure, upload, remove, find }
})
