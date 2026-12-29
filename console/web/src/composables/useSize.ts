// An element's size on screen, for a drawing laid out in pixels.
import { onBeforeUnmount, ref, watch, type Ref } from 'vue'

export function useSize(host: Ref<HTMLElement | null>, width: number, height: number) {
  const size = ref({ width, height })
  let observer: ResizeObserver | null = null
  watch(
    host,
    (el) => {
      observer?.disconnect()
      if (!el || typeof ResizeObserver === 'undefined') return
      observer = new ResizeObserver(([entry]) => {
        const { width: w, height: h } = entry.contentRect
        if (w > 0 && h > 0) size.value = { width: w, height: h }
      })
      observer.observe(el)
    },
    { immediate: true, flush: 'post' },
  )
  onBeforeUnmount(() => observer?.disconnect())
  return size
}
