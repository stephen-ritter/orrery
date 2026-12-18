import { describe, expect, it } from 'vitest'
import { createParser, type StreamEvent } from '@/api/stream'

function parse(chunks: string[]): { events: StreamEvent[]; retry: number[] } {
  const events: StreamEvent[] = []
  const retry: number[] = []
  const parser = createParser((e) => events.push(e), (ms) => retry.push(ms))
  for (const chunk of chunks) parser.feed(chunk)
  return { events, retry }
}

describe('createParser', () => {
  it('reads named events, their ids and multi-line data across chunk boundaries', () => {
    const { events } = parse(['id: 7\nevent: run\nda', 'ta: {"a":\ndata: 1}\n\n', 'event: end\ndata: {}\n\n'])
    expect(events).toEqual([
      { event: 'run', data: '{"a":\n1}', id: '7' },
      { event: 'end', data: '{}', id: '7' },
    ])
  })

  it('skips comments, defaults the event name and honours CRLF and retry', () => {
    const { events, retry } = parse([': keep-alive\r\nretry: 1500\r\ndata: hi\r\n\r\n'])
    expect(events).toEqual([{ event: 'message', data: 'hi', id: null }])
    expect(retry).toEqual([1500])
  })

  it('dispatches nothing for an event with no data', () => {
    expect(parse(['event: run\n\n']).events).toEqual([])
  })
})
