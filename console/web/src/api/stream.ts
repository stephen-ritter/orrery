import { session } from '@/auth/session'

/** One server-sent event. */
export interface StreamEvent {
  event: string
  data: string
  id: string | null
}

/** Split a server-sent event stream into events; feed it text as it arrives. */
export function createParser(onEvent: (event: StreamEvent) => void, onRetry?: (ms: number) => void) {
  let buffer = ''
  let event = 'message'
  let data: string[] = []
  let id: string | null = null

  function line(text: string): void {
    if (text === '') {
      if (data.length) onEvent({ event, data: data.join('\n'), id })
      event = 'message'
      data = []
      return
    }
    if (text.startsWith(':')) return
    const colon = text.indexOf(':')
    const field = colon < 0 ? text : text.slice(0, colon)
    let value = colon < 0 ? '' : text.slice(colon + 1)
    if (value.startsWith(' ')) value = value.slice(1)
    if (field === 'event') event = value
    else if (field === 'data') data.push(value)
    else if (field === 'id') id = value
    else if (field === 'retry' && /^\d+$/.test(value)) onRetry?.(Number(value))
  }

  return {
    feed(chunk: string): void {
      buffer += chunk
      const lines = buffer.split(/\r\n|\r|\n/)
      buffer = lines.pop() ?? ''
      for (const text of lines) line(text)
    },
  }
}

export interface StreamOptions {
  onOpen?: () => void
  onError?: () => void
  /** Handlers by event name; each gets the event's data text. */
  handlers: Record<string, (data: string) => void>
}

export interface Stream {
  close(): void
}

/**
 * Follow a server-sent event stream. Signed out, the browser's EventSource does it; signed
 * in, a fetch carries the bearer token, reconnects with `Last-Event-ID` and stops on `end`.
 */
export function openStream(url: string, options: StreamOptions): Stream {
  if (!session.token()) return eventSource(url, options)
  return fetchStream(url, options)
}

function eventSource(url: string, options: StreamOptions): Stream {
  const source = new EventSource(url)
  source.onopen = () => options.onOpen?.()
  source.onerror = () => options.onError?.()
  for (const [kind, handle] of Object.entries(options.handlers)) {
    source.addEventListener(kind, (event) => handle((event as MessageEvent<string>).data))
  }
  return { close: () => source.close() }
}

function fetchStream(url: string, options: StreamOptions): Stream {
  let closed = false
  let lastId: string | null = null
  let retryMs = 3000
  let controller: AbortController | null = null

  async function run(): Promise<void> {
    while (!closed) {
      controller = new AbortController()
      try {
        const headers: Record<string, string> = { Accept: 'text/event-stream' }
        const token = session.token()
        if (token) headers.Authorization = `Bearer ${token}`
        if (lastId) headers['Last-Event-ID'] = lastId
        const response = await fetch(url, { headers, signal: controller.signal, cache: 'no-store' })
        if (response.status === 401) {
          void session.signIn()
          return
        }
        if (!response.ok || !response.body) throw new Error(`${response.status}`)
        options.onOpen?.()
        const parser = createParser(
          (event) => {
            if (event.id !== null) lastId = event.id
            options.handlers[event.event]?.(event.data)
            if (event.event === 'end') closed = true
          },
          (ms) => (retryMs = ms),
        )
        const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
        while (!closed) {
          const { value, done } = await reader.read()
          if (done) break
          parser.feed(value)
        }
        await reader.cancel().catch(() => undefined)
      } catch {
        if (closed) return
      }
      if (closed) return
      options.onError?.()
      await new Promise((resolve) => setTimeout(resolve, retryMs))
    }
  }

  void run()
  return {
    close(): void {
      closed = true
      controller?.abort()
    },
  }
}
