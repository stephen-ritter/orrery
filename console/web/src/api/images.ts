import { ref, watch, type Ref } from 'vue'
import { ApiError, authFetch } from '@/api/client'
import { session } from '@/auth/session'

const KEEP = 64
const cache = new Map<string, Promise<string>>()

/**
 * A URL an <img> or download link can use for an API image. Signed out it is the API URL;
 * signed in it is a blob URL fetched with the bearer token, kept for the last few images.
 */
export function imageUrl(url: string): Promise<string> {
  if (!session.token()) return Promise.resolve(url)
  const known = cache.get(url)
  if (known) {
    cache.delete(url)
    cache.set(url, known)
    return known
  }
  const loading = authFetch(url).then(async (response) => {
    if (!response.ok) throw new ApiError(response.status, `${response.status} ${response.statusText}`, null)
    return URL.createObjectURL(await response.blob())
  })
  loading.catch(() => cache.delete(url))
  cache.set(url, loading)
  while (cache.size > KEEP) {
    const [oldest, blob] = cache.entries().next().value as [string, Promise<string>]
    cache.delete(oldest)
    void blob.then((u) => u.startsWith('blob:') && URL.revokeObjectURL(u)).catch(() => undefined)
  }
  return loading
}

/** Follow ``src`` with the URL to show; undefined until it has loaded. */
export function useImageUrl(src: Ref<string | null>): Ref<string | undefined> {
  const shown = ref<string | undefined>()
  watch(
    src,
    (url) => {
      if (!url) {
        shown.value = undefined
        return
      }
      void imageUrl(url)
        .then((resolved) => {
          if (src.value === url) shown.value = resolved
        })
        .catch(() => undefined)
    },
    { immediate: true },
  )
  return shown
}

/** Start loading an image ahead of showing it. */
export function prefetchImage(url: string): void {
  if (session.token()) void imageUrl(url).catch(() => undefined)
  else new Image().src = url
}
