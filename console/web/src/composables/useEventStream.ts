import { onBeforeUnmount, ref, watch, type Ref } from 'vue'
import { openStream, type Stream } from '@/api/stream'

type Handlers = Record<string, (data: unknown) => void>

/**
 * Follow a server-sent event stream while the component lives. The browser reconnects
 * on its own and resumes with `Last-Event-ID`; the server's `end` event closes it.
 */
export function useEventStream(url: Ref<string | null>, handlers: Handlers) {
  const connected = ref(false)
  let source: Stream | null = null

  function close(): void {
    source?.close()
    source = null
    connected.value = false
  }

  function open(target: string): void {
    close()
    const parsed: Record<string, (data: string) => void> = { end: () => close() }
    for (const [kind, handle] of Object.entries(handlers)) {
      parsed[kind] = (data) => {
        try {
          handle(JSON.parse(data))
        } catch (err) {
          console.error(`bad ${kind} event`, err)
        }
      }
    }
    source = openStream(target, {
      onOpen: () => (connected.value = true),
      onError: () => (connected.value = false),
      handlers: parsed,
    })
  }

  watch(url, (target) => (target ? open(target) : close()), { immediate: true })
  onBeforeUnmount(close)
  return { connected, close }
}
