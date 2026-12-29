// The live run against its approach rules, the call at a flying route's hold, and the abort
// (`docs/forward-prediction.md`).
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { api } from '@/api/client'
import type { AbortResult, BoardLine, Gate, LiveSafety, Prediction } from '@/api/types'

/** Milliseconds between looks at the live run. */
const POLL_MS = 2000

/**
 * Follow the run `runId` names while `flying`, and the plan `plan` flying on it; `changed` is
 * called once a call or an abort changes a plan's flight.
 */
export function useApproach(
  runId: () => string | undefined,
  flying: () => boolean,
  plan: () => Prediction | null,
  changed: () => Promise<void>,
) {
  const safety = ref<LiveSafety | null>(null)
  const board = ref<BoardLine[]>([])
  const aborted = ref<AbortResult | null>(null)
  const busy = ref(false)
  const error = ref<string | null>(null)
  /** The run time of the newest look. */
  const now = ref<number | null>(null)
  let poll = 0
  let asking = false

  /** The first hold of the flying plan that has had no call. */
  const waiting = computed<Gate | null>(() => plan()?.flight?.gates?.find((g) => g.state === 'waiting') ?? null)
  /** Whether that hold has been reached, so it takes a call. */
  const open = computed(() => !!waiting.value && (now.value ?? -Infinity) >= waiting.value.t)
  /** Whether the live run needs a look: a broken rule, a drift that is not clear, or a hold. */
  const alert = computed<'danger' | 'hold' | null>(() => {
    if (safety.value?.pairs.some((p) => p.broken.length || !p.drift.clear)) return 'danger'
    return open.value ? 'hold' : null
  })

  async function look(): Promise<void> {
    const id = runId()
    if (!id || !flying() || asking) return
    asking = true
    try {
      safety.value = (await api.runSafety(id)).safety
      if (safety.value) now.value = safety.value.t
      const p = plan()
      const gate = waiting.value
      if (p && gate) {
        const got = await api.gateBoard(id, p.id, gate.goal)
        board.value = got.board
        now.value = got.t
      } else board.value = []
    } catch {
      /* the next look retries */
    } finally {
      asking = false
    }
  }

  watch(
    () => [runId(), flying()] as const,
    ([id, up]) => {
      window.clearInterval(poll)
      safety.value = null
      now.value = null
      board.value = []
      aborted.value = null
      error.value = null
      if (!id || !up) return
      void look()
      poll = window.setInterval(() => void look(), POLL_MS)
    },
    { immediate: true },
  )
  onBeforeUnmount(() => window.clearInterval(poll))

  async function act(run: (id: string) => Promise<void>): Promise<void> {
    const id = runId()
    if (!id) return
    busy.value = true
    error.value = null
    try {
      await run(id)
      await changed()
      await look()
    } catch (err) {
      error.value = err instanceof Error ? err.message : String(err)
    } finally {
      busy.value = false
    }
  }

  /** Make the call at the open hold. */
  function call(what: 'go' | 'no-go'): Promise<void> {
    return act(async (id) => {
      const p = plan()
      const gate = waiting.value
      if (p && gate) await api.decideGate(id, p.id, gate.goal, what)
    })
  }

  /** Drop every plan's burns and fly `vehicle`'s retreat. */
  function abort(vehicle: string): Promise<void> {
    return act(async (id) => {
      aborted.value = await api.abortRun(id, vehicle)
    })
  }

  return { safety, board, waiting, open, now, alert, aborted, busy, error, look, call, abort }
}

export type ApproachWatch = ReturnType<typeof useApproach>
