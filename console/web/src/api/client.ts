import type {
  AbortResult,
  AccessEvent,
  BoardLine,
  Briefing,
  CrewRun,
  DelayOverride,
  DeviceTraceFilter,
  DeviceTracePage,
  Draft,
  EditOp,
  FirmwareBuild,
  FirmwarePlan,
  FlightGrade,
  FlightRecord,
  FlightTimeline,
  FrameIndex,
  Gate,
  GroundCommand,
  InstructorCommand,
  Library,
  LinkMode,
  LiveSafety,
  Maneuver,
  ModelEntry,
  MujocoEntry,
  MujocoLayout,
  PackDetail,
  PackEntry,
  PathQuery,
  PlanDeviation,
  Prediction,
  PredictionStart,
  Registry,
  Report,
  Reservation,
  Route,
  RunComponents,
  RunOptions,
  RunRecord,
  RunTimeline,
  ScenarioFile,
  ScenarioSummary,
  SlotRow,
  SystemFacts,
  TrackSummary,
} from './types'
import type { JsonSchema } from '@/schema/model'
import { session } from '@/auth/session'
import type { Crew } from '@/components/run/crew'

/** An API failure; `detail` is the server's explanation and `body` the full JSON reply. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly detail: string,
    readonly body: unknown,
  ) {
    super(detail)
    this.name = 'ApiError'
  }
}

/** Headers for an API call: the bearer token when signed in, plus ``extra``. */
export function authHeaders(extra: Record<string, string> = {}): Record<string, string> {
  const token = session.token()
  return token ? { ...extra, Authorization: `Bearer ${token}` } : extra
}

/** fetch an API URL with the caller's token; a 401 starts sign-in again. */
export async function authFetch(url: string, init: RequestInit = {}): Promise<Response> {
  let response: Response
  try {
    response = await fetch(url, {
      ...init,
      headers: authHeaders((init.headers as Record<string, string> | undefined) ?? {}),
    })
  } catch {
    throw new ApiError(0, 'The console server is not answering.', null)
  }
  if (response.status === 401 && session.state.enabled) void session.signIn()
  return response
}

async function failure(response: Response): Promise<ApiError> {
  const text = await response.text()
  let data: unknown = text
  try {
    data = text ? JSON.parse(text) : null
  } catch {
    /* plain text */
  }
  const detail = describe(data) ?? `${response.status} ${response.statusText}`
  if (response.status === 403) return new ApiError(403, `Not permitted: ${detail}`, data)
  return new ApiError(response.status, detail, data)
}

async function request<T>(method: string, url: string, body?: unknown): Promise<T> {
  const response = await authFetch(url, {
    method,
    headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  if (response.status === 204) return undefined as T
  if (!response.ok) throw await failure(response)
  const text = await response.text()
  try {
    return (text ? JSON.parse(text) : null) as T
  } catch {
    return text as T
  }
}

function describe(data: unknown): string | null {
  if (data && typeof data === 'object' && 'detail' in data) {
    const detail = (data as { detail: unknown }).detail
    if (typeof detail === 'string') return detail
    if (Array.isArray(detail)) {
      return detail
        .map((d) => (d && typeof d === 'object' && 'msg' in d ? String(d.msg) : String(d)))
        .join('; ')
    }
  }
  return typeof data === 'string' && data ? data : null
}

const enc = encodeURIComponent
const lastQuery = (last?: number) => (last === undefined ? '' : `?last=${last}`)

function query(values: Record<string, string | number | undefined>): string {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(values)) if (value !== undefined) params.set(key, String(value))
  const text = params.toString()
  return text ? `?${text}` : ''
}

/** GET `url` as little-endian float64 values. */
async function float64s(url: string): Promise<{ values: Float64Array }> {
  const response = await authFetch(url)
  if (!response.ok) throw await failure(response)
  return { values: new Float64Array(await response.arrayBuffer()) }
}

/** A file's contents as base64, for a JSON upload. */
async function base64Of(file: Blob): Promise<string> {
  const bytes = new Uint8Array(await file.arrayBuffer())
  let text = ''
  for (let i = 0; i < bytes.length; i += 0x8000) text += String.fromCharCode(...bytes.subarray(i, i + 0x8000))
  return btoa(text)
}

function scenarioUrl(id: string): string {
  const [library, stem] = id.split('/')
  return `/api/scenarios/${enc(library)}/${enc(stem)}`
}

async function archive(url: string): Promise<Blob> {
  const response = await authFetch(url)
  if (!response.ok) throw await failure(response)
  return response.blob()
}

/** Save `blob` as a file named `filename` through the browser's download. */
export function saveBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.click()
  URL.revokeObjectURL(url)
}

export const api = {
  schema: () => request<JsonSchema>('GET', '/api/schema'),
  registry: () => request<Registry>('GET', '/api/registry'),

  scenarios: () =>
    request<{ libraries: Library[]; scenarios: ScenarioSummary[] }>('GET', '/api/scenarios'),
  scenario: (id: string) => request<ScenarioFile>('GET', scenarioUrl(id)),
  saveScenario: (id: string, text: string, etag: string) =>
    request<{ id: string; etag: string }>('PUT', scenarioUrl(id), { text, etag }),
  createScenario: (body: { library?: string; stem: string; text?: string; source?: string }) =>
    request<{ id: string; etag: string }>('POST', '/api/scenarios', body),
  deleteScenario: (id: string, etag?: string) =>
    request<void>('DELETE', scenarioUrl(id) + (etag ? `?etag=${enc(etag)}` : '')),

  validate: (text: string, stem: string) => request<Report>('POST', '/api/validate', { text, stem }),
  edit: (text: string, stem: string, ops: EditOp[]) =>
    request<{ text: string; report: Report }>('POST', '/api/edit', { text, stem, ops }),
  firmwarePlan: (text: string, stem: string) =>
    request<FirmwarePlan>('POST', '/api/firmware/plan', { text, stem }),
  /** Start building the scenario text's firmware, or follow the build already under way. */
  startBuild: (text: string, stem: string) => request<FirmwareBuild>('POST', '/api/builds', { text, stem }),
  build: (id: string) => request<FirmwareBuild>('GET', `/api/builds/${enc(id)}`),
  /** The scenario's COSMOS setup as a zip. */
  cosmosPlugin: async (text: string, stem: string, truth: boolean, slotBase = 0): Promise<Blob> => {
    const response = await authFetch('/api/cosmos/plugin', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text, stem, truth, slot_base: slotBase }),
    })
    if (!response.ok) throw await failure(response)
    return response.blob()
  },

  /** The COSMOS setup of an active run, on the slots it flies in. */
  runCosmosPlugin: async (id: string, truth: boolean): Promise<Blob> => {
    const response = await authFetch(`/api/runs/${enc(id)}/cosmos-plugin?truth=${truth}`)
    if (!response.ok) throw await failure(response)
    return response.blob()
  },

  /** Every model a scenario may name: uploads, then examples, then scryer's own. */
  models: () => request<{ models: ModelEntry[] }>('GET', '/api/models'),
  modelFileUrl: (name: string, file: string) => `/api/models/${enc(name)}/files/${enc(file)}`,
  /** Fetch one file of a model's set, for the preview. */
  modelFile: async (name: string, file: string): Promise<Blob> => {
    const response = await authFetch(`/api/models/${enc(name)}/files/${enc(file)}`)
    if (!response.ok) throw await failure(response)
    return response.blob()
  },
  /** Store an OBJ with its MTL and textures under `name`, replacing an upload of that name. */
  uploadModel: async (name: string, files: File[]) => {
    const body: Record<string, string> = {}
    for (const file of files) body[file.name] = await base64Of(file)
    return request<ModelEntry>('PUT', `/api/models/${enc(name)}`, { files: body })
  },
  deleteModel: (name: string) => request<{ removed: string }>('DELETE', `/api/models/${enc(name)}`),

  /** Every MuJoCo model a `[[mujoco]]` scene may fly: uploads, then examples. */
  mujocoModels: () => request<{ models: MujocoEntry[] }>('GET', '/api/mujoco'),
  /** A MuJoCo model's geoms at its starting pose, as MuJoCo laid it out. */
  mujocoLayout: (name: string) => request<MujocoLayout>('GET', `/api/mujoco/${enc(name)}/layout`),
  /** A MuJoCo model's XML, as stored. */
  mujocoFile: async (name: string): Promise<string> => {
    const response = await authFetch(`/api/mujoco/${enc(name)}/model.xml`)
    if (!response.ok) throw await failure(response)
    return response.text()
  },
  /** Store one MuJoCo XML file under `name`; the world loads it with MuJoCo to check it. */
  uploadMujoco: async (name: string, file: File) =>
    request<MujocoEntry>('PUT', `/api/mujoco/${enc(name)}`, { xml: await file.text() }),
  deleteMujoco: (name: string) => request<{ removed: string }>('DELETE', `/api/mujoco/${enc(name)}`),

  packs: () => request<{ packs: PackEntry[] }>('GET', '/api/packs'),
  pack: (ref: string) => request<PackDetail>('GET', `/api/packs/${enc(ref)}`),
  /** Install a pack zip; control checks it whole and gives each service its part. */
  installPack: async (file: File): Promise<PackEntry> => {
    const response = await authFetch('/api/packs', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/zip' },
      body: file,
    })
    if (!response.ok) throw await failure(response)
    return (await response.json()) as PackEntry
  },
  removePack: (ref: string) => request<{ removed: string }>('DELETE', `/api/packs/${enc(ref)}`),

  runs: () => request<{ runs: RunRecord[] }>('GET', '/api/runs'),
  run: (id: string) => request<RunRecord>('GET', `/api/runs/${enc(id)}`),
  startRun: (
    body: {
      scenario_id: string
      etag?: string
      run_until_stopped?: boolean
      crew?: Crew
      reservation?: string
      /** A plan made on the same text before launch, flown from the run's start. */
      plan?: string
    } & Partial<RunOptions>,
  ) => request<RunRecord>('POST', '/api/runs', body),
  /** Hold consecutive flight slots, and so ground ports, for the scenario text's spacecraft. */
  reserve: (text: string, stem: string) => request<Reservation>('POST', '/api/reservations', { text, stem }),
  renew: (id: string) => request<Reservation>('PUT', `/api/reservations/${enc(id)}`),
  release: (id: string) => request<void>('DELETE', `/api/reservations/${enc(id)}`),
  /** Every flight slot with its ground ports and what holds it. */
  ports: () => request<{ slots: SlotRow[] }>('GET', '/api/ports'),
  setCrew: (id: string, crew: Crew) => request<RunRecord>('PUT', `/api/runs/${enc(id)}/crew`, { crew }),

  /** The runs the signed-in user is crew on, as a crew member sees them. */
  myRuns: () => request<{ runs: CrewRun[] }>('GET', '/api/me/runs'),
  myBriefing: (id: string) => request<Briefing>('GET', `/api/me/runs/${enc(id)}/briefing`),
  myResult: (id: string) => request<FlightGrade>('GET', `/api/me/runs/${enc(id)}/result`),
  myRunEventsUrl: (id: string) => `/api/me/runs/${enc(id)}/events`,
  stopRun: (id: string) => request<RunRecord>('POST', `/api/runs/${enc(id)}/stop`),
  pauseRun: (id: string) => request<RunRecord>('POST', `/api/runs/${enc(id)}/pause`),
  resumeRun: (id: string) => request<RunRecord>('POST', `/api/runs/${enc(id)}/resume`),
  setPace: (id: string, pace: number | null) =>
    request<RunRecord>('POST', `/api/runs/${enc(id)}/pace`, { pace }),
  setContact: (id: string, vehicle: string, state: LinkMode, note = '') =>
    request<{ vehicles: string[]; state: LinkMode }>('POST', `/api/runs/${enc(id)}/contact`, { vehicle, state, note }),
  /** Override a spacecraft's one-way delay; an empty override restores the light time. */
  setDelay: (id: string, vehicle: string, override: DelayOverride) =>
    request<{ vehicles: string[] } & DelayOverride>('POST', `/api/runs/${enc(id)}/delay`, {
      vehicle,
      ...override,
    }),
  /** Apply an instructor command at the run's next tick; the reply names the tick. */
  inject: (id: string, command: InstructorCommand) =>
    request<{ ok: boolean; tick: number; sim_time_s: number } & Record<string, unknown>>(
      'POST',
      `/api/runs/${enc(id)}/inject`,
      command,
    ),
  /** The ground commands each of a run's spacecraft takes. */
  commands: (id: string) =>
    request<{ vehicles: Record<string, GroundCommand[]> }>('GET', `/api/runs/${enc(id)}/commands`),
  timeline: (id: string) => request<RunTimeline>('GET', `/api/runs/${enc(id)}/timeline`),
  /** Open scenario text for planning before launch; the same text opens on the plans it has. */
  openDraft: (body: { scenario_id: string; stem: string; text: string }) => request<Draft>('POST', '/api/drafts', body),
  draft: (id: string) => request<Draft>('GET', `/api/drafts/${enc(id)}`),
  /** The plans made before launch for the scenario text a run flies. */
  runDraft: (id: string) =>
    request<{ id: string | null; predictions: Prediction[] }>('GET', `/api/runs/${enc(id)}/draft`),
  /** Every prediction of a run, or of a draft. */
  predictions: (id: string) =>
    request<{ predictions: Prediction[] }>('GET', `/api/runs/${enc(id)}/predictions`),
  /**
   * Fly a copy of the run `horizon_s` ahead: from a snapshot at its next tick, or from an
   * earlier prediction's (`from`), flying `maneuvers`, or a `route` worked out into them.
   */
  predict: (
    id: string,
    horizon_s: number,
    plan?: { from?: string; maneuvers?: Maneuver[]; route?: Route },
    start?: PredictionStart,
  ) => request<Prediction>('POST', `/api/runs/${enc(id)}/predictions`, { horizon_s, ...plan, ...(start ? { start } : {}) }),
  /** Fly `copies` copies of a finished prediction with what the ground may have wrong. */
  spreadPrediction: (id: string, predictionId: string, copies: number) =>
    request<Prediction>('POST', `/api/runs/${enc(id)}/predictions/${enc(predictionId)}/spread`, { copies }),
  /** Delete a prediction's spread, stopping it if it is being flown. */
  dropSpread: (id: string, predictionId: string) =>
    request<Prediction>('DELETE', `/api/runs/${enc(id)}/predictions/${enc(predictionId)}/spread`),
  /** Schedule a finished plan's burns on the live run as FCS commands. */
  flyPlan: (id: string, predictionId: string) =>
    request<Prediction>('POST', `/api/runs/${enc(id)}/predictions/${enc(predictionId)}/fly`),
  /** Drop a flying plan's burns that have not fired. */
  withdrawPlan: (id: string, predictionId: string) =>
    request<Prediction>('DELETE', `/api/runs/${enc(id)}/predictions/${enc(predictionId)}/fly`),
  /** The go/no-go board at a flying route's hold. */
  gateBoard: (id: string, predictionId: string, goal: number) =>
    request<{ t: number | null; gate: Gate; board: BoardLine[] }>(
      'GET',
      `/api/runs/${enc(id)}/predictions/${enc(predictionId)}/gates/${goal}`,
    ),
  /** Send a route's burns up to its next hold on a go, or drop them on a no-go. */
  decideGate: (id: string, predictionId: string, goal: number, call: 'go' | 'no-go') =>
    request<Prediction>('POST', `/api/runs/${enc(id)}/predictions/${enc(predictionId)}/gates/${goal}`, { call }),
  /** How the live run stands by its approach rules; null in a scenario without any. */
  runSafety: (id: string) => request<{ safety: LiveSafety | null }>('GET', `/api/runs/${enc(id)}/safety`),
  /** Drop every plan's burns, stop the vehicle's burn and fly its retreat. */
  abortRun: (id: string, vehicle: string) =>
    request<AbortResult>('POST', `/api/runs/${enc(id)}/abort`, { vehicle }),
  /** How far the live run is from a finished prediction now; null before it starts or after. */
  deviation: (id: string, predictionId: string) =>
    request<{ deviation: PlanDeviation | null }>('GET', `/api/runs/${enc(id)}/predictions/${enc(predictionId)}/deviation`),
  /** Delete a prediction and every plan based on it; returns the ids deleted. */
  deletePrediction: (id: string, predictionId: string) =>
    request<{ deleted: string[] }>('DELETE', `/api/runs/${enc(id)}/predictions/${enc(predictionId)}`),
  predictionTrackBase: (runId: string, predictionId: string) => `/api/predictions/${enc(`${runId}.${predictionId}`)}/track`,
  components: (id: string) => request<RunComponents>('GET', `/api/runs/${enc(id)}/components`),
  deleteRun: (id: string) => request<void>('DELETE', `/api/runs/${enc(id)}`),
  runScenario: (id: string) => request<{ text: string }>('GET', `/api/runs/${enc(id)}/scenario`),
  /** Each camera's frame count and frames; `last` keeps only the newest frames. */
  runFrames: (id: string, last?: number) =>
    request<FrameIndex>('GET', `/api/runs/${enc(id)}/frames${lastQuery(last)}`),
  runFrameUrl: (id: string, name: string) => `/api/runs/${enc(id)}/frames/${name}`,

  flights: () => request<{ flights: FlightRecord[] }>('GET', '/api/flights'),

  /** A page of a run's or flight record's pack device trace, the lines after `after`. */
  deviceTrace: (kind: 'run' | 'flight', key: string, filter: DeviceTraceFilter, after = 0) =>
    request<DeviceTracePage>(
      'GET',
      `/api/${kind === 'run' ? 'runs' : 'flights'}/${enc(key)}/devices${query({
        vehicle: filter.vehicle,
        device: filter.device,
        kind: filter.kind,
        faulted: filter.faulted ? 'true' : undefined,
        after,
      })}`,
    ),

  /** The track routes of a run (`runs/<id>`) or a flight record (`flights/<name>`). */
  trackBase: (kind: 'run' | 'flight', key: string) => `/api/${kind === 'run' ? 'runs' : 'flights'}/${enc(key)}/track`,
  trackSummary: (base: string) => request<TrackSummary>('GET', base),
  /** Exact recorded rows covering `[since, until]` from `since`, as many as one reply carries. */
  trackRows: async (base: string, since: number, until: number) =>
    (await float64s(`${base}/rows${query({ since, until })}`)).values,
  trackAccess: (base: string, since: number, until: number) =>
    request<{ events: AccessEvent[] }>('GET', `${base}/access${query({ since, until })}`),
  /** A reduced path per spacecraft: its vertex count, then `t, x, y, z` per vertex. */
  trackPath: async (base: string, q: PathQuery) => {
    const { eye, follow, ...rest } = q
    const camera = follow
      ? { follow: follow.k, offset: follow.offset.join(','), follow_since: follow.since, follow_until: follow.until }
      : {}
    return (await float64s(`${base}/path${query({ ...rest, eye: eye?.join(','), ...camera })}`)).values
  },
  flightFrames: (name: string, last?: number) =>
    request<FrameIndex>('GET', `/api/flights/${enc(name)}/frames${lastQuery(last)}`),
  flightFrameUrl: (name: string, frame: string) => `/api/flights/${enc(name)}/frames/${frame}`,
  /** The flight record's files as one zip. */
  /** Add the flight record in a downloaded zip; control refuses a name it already holds. */
  uploadFlight: async (file: File): Promise<FlightRecord> => {
    const response = await authFetch('/api/flights', {
      method: 'POST',
      headers: { 'Content-Type': 'application/zip' },
      body: file,
    })
    if (!response.ok) throw await failure(response)
    return (await response.json()) as FlightRecord
  },
  flightArchive: (name: string) => archive(`/api/flights/${enc(name)}/archive`),
  /** A finished run's files, with its flight record beside them, as one zip. */
  runArchive: (id: string) => archive(`/api/runs/${enc(id)}/archive`),
  flightLog: (name: string) => request<{ text: string }>('GET', `/api/flights/${enc(name)}/log`),
  flightGrade: (name: string) => request<FlightGrade>('GET', `/api/flights/${enc(name)}/grade`),
  /** The flight's debrief timeline, plotted series and limits, built from its record. */
  flightTimeline: (name: string) => request<FlightTimeline>('GET', `/api/flights/${enc(name)}/timeline`),

  version: () => request<{ version: string }>('GET', '/api/version'),
  system: () => request<SystemFacts>('GET', '/api/system'),
  reset: () => request<{ exit_code: number; output: string }>('POST', '/api/system/reset'),
}
