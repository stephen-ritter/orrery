/** Wire types of the console API (`console/api.py`). */
import type { TrackHeader } from '@/globe/track'

export type PathPart = string | number
export type DocPath = PathPart[]

export interface Library {
  key: string
  title: string
  writable: boolean
  root: string
}

export interface CameraRef {
  camera_id: number
  parent: string | null
}

export interface ScenarioSummary {
  id: string
  library: string
  stem: string
  writable: boolean
  modified: number
  bytes: number
  etag: string
  title?: string | null
  duration?: number | null
  spacecraft?: string[]
  cameras?: CameraRef[]
  ground_stations?: number
  parse_error?: string
}

export interface ScenarioFile {
  id: string
  library: string
  stem: string
  text: string
  etag: string
  writable: boolean
}

export interface Diagnostic {
  severity: 'error' | 'warning'
  source: 'toml' | 'schema' | 'orrery'
  message: string
  path: DocPath | null
  line: number | null
  column: number | null
}

export type ScenarioDoc = Record<string, unknown>

export interface Report {
  ok: boolean
  diagnostics: Diagnostic[]
  doc: ScenarioDoc | null
  lines: { path: DocPath; line: number }[]
}

export interface EditOp {
  op: 'set' | 'remove' | 'append' | 'move'
  path: DocPath
  value?: unknown
  to?: number
}

export interface VehiclePlan {
  vehicle: string
  status: 'current' | 'rebuild' | 'build' | 'blocked'
  apps: string[]
  predicted: string | null
  stamped: string | null
  reasons: string[]
  apps_added: string[]
  apps_removed: string[]
}

export interface FirmwarePlan {
  vehicles: VehiclePlan[]
  cfs_pin: string | null
  core_fetched: boolean
  needs_build: boolean
  notes: string[]
}

export type RunStatus =
  | 'preparing'
  | 'building'
  | 'booting'
  | 'flying'
  | 'collecting'
  | 'finishing'
  | 'succeeded'
  | 'failed'
  | 'stopped'
  | 'interrupted'

export interface RunOptions {
  duration: number | null
  /** Simulated seconds per wall second; null runs as fast as the host allows. */
  pace?: number | null
}

/** The flying world's time control; `tick` and `sim_time_s` are where the last command applied. */
export interface RunClock {
  paused: boolean
  /** Simulated seconds per wall second; null runs unpaced. */
  pace: number | null
  tick: number | null
  sim_time_s: number | null
  /** When the last time command applied (UTC). */
  at: string | null
}

/** Instructor link modes, as the link emulator names them. */
export const LINK_MODES = ['enforce', 'force-link', 'outage', 'uplink-loss', 'downlink-loss'] as const
export type LinkMode = (typeof LINK_MODES)[number]

/** One fault a component takes; `unit` is null when it takes no value. */
export interface FaultSpec {
  fault: string
  unit: string | null
  help: string
}

/** A faultable part of a spacecraft, named as the scenario names it. */
export interface FaultComponent {
  name: string
  kind: string
  faults: FaultSpec[]
}

export interface RunComponents {
  vehicles: Record<string, FaultComponent[]>
  apps: Record<string, string[]>
}

/** A command the instructor sends to a flying run (fault, clear, link, delay, note, uplink). */
export interface InstructorCommand {
  kind: 'fault' | 'clear' | 'link' | 'delay' | 'note' | 'uplink'
  vehicle?: string
  component?: string
  fault?: string
  value?: number | number[]
  app?: string
  mode?: LinkMode
  note?: string
  text?: string
}

/** A command the world applied, with the tick it applied at. */
export interface TimelineEvent {
  kind: string
  source: 'instructor' | 'scenario'
  args: Record<string, unknown>
  result: Record<string, unknown>
  tick: number
  sim_time_s: number
  event?: number
}

/** A scenario `[[events]]` entry and whether it has fired. */
export interface ScheduledEvent {
  index: number
  fired: boolean
  at?: number
  when?: { vehicle: string; field: string; op: string; value: number }
  action: Record<string, unknown> & { kind: string }
}

export interface RunTimeline {
  events: TimelineEvent[]
  scheduled: ScheduledEvent[]
}

/** One objective's result in a flight's grade. */
export interface ObjectiveResult {
  id: string
  description: string
  kind: string
  vehicle: string
  required: boolean
  weight: number
  status: 'met' | 'missed' | 'no data'
  measured: number | null
  unit: string
  target: string
  /** Simulated seconds from the start of the run when the result was decided. */
  decided_s: number | null
  evidence: string[]
}

/** The counts a run or flight list shows; `passed` is null for a scenario with no objectives. */
export interface GradeSummary {
  met: number
  total: number
  score: number | null
  passed: boolean | null
}

/** A flight graded against its scenario's `[[objectives]]`. */
export interface FlightGrade extends GradeSummary {
  objectives: ObjectiveResult[]
  error?: string
  source?: 'stored' | 'graded'
  matches_stored?: boolean | null
}

export interface FlightSummary {
  /** How the run ended (`ok`, `failed`, `stalled`); not a grade. */
  run_status?: string
  grade?: GradeSummary
  healthy?: boolean | null
  exit_code?: number | null
  finished_utc?: string
  declared_duration?: string
  [key: string]: unknown
}

/** One spacecraft's firmware during a run, as control reports it. */
export type BuildState = 'waiting' | 'queued' | 'building' | 'built' | 'stored' | 'failed'

/** A firmware build started ahead of a run: each spacecraft's state and progress from 0 to 1. */
export interface FirmwareBuild {
  id: string
  stem: string
  state: 'building' | 'built' | 'failed'
  error: string | null
  vehicles: Record<string, { state: BuildState; progress: number }>
  stamps: Record<string, string>
  log: string[]
}

/** The ground ports COSMOS dials for one spacecraft. */
export interface GroundPorts {
  downlink: number
  uplink: number
  cfdp: number
  truth: number
}

/** One spacecraft in its flight slot, with its COSMOS targets and ground ports. */
export interface VehiclePorts {
  name: string
  slot: number
  target: string
  truth_target: string
  ports: GroundPorts
}

/** Flight slots held for a scenario about to fly; its ports are the run's. */
export interface Reservation {
  id: string
  stem: string
  base: number
  slots: [number, number]
  owner: string | null
  /** When the hold lapses, in seconds since the epoch. */
  expires: number
  vehicles: VehiclePorts[]
}

/** One flight slot: free, reserved for a scenario, or flying a run. */
export interface SlotRow extends Partial<Omit<VehiclePorts, 'slot' | 'ports'>> {
  slot: number
  state: 'free' | 'reserved' | 'flying'
  ports: GroundPorts
  stem?: string
  run?: string
  status?: RunStatus
  reservation?: string
  owner?: string | null
  expires?: number
}

export interface RunRecord {
  id: string
  scenario_id: string
  stem: string
  title: string | null
  created: string
  status: RunStatus
  options: RunOptions
  vehicles: string[]
  cameras: CameraRef[]
  firmware: FirmwarePlan | null
  builds?: Record<string, BuildState>
  phases: Partial<Record<RunStatus, string>>
  finished: string | null
  exit_code: number | null
  flight_dir: string | null
  flight: FlightSummary | null
  error: string | null
  clock?: RunClock
  /** Each spacecraft's instructor link mode, once one was set. */
  links?: Record<string, LinkMode>
  /** Each spacecraft's instructor delay override, once one was set. */
  delays?: Record<string, DelayOverride>
  /** Each spacecraft's one-way link delay in force [s], as the world last reported it. */
  link_delays?: Record<string, number>
  /** Each crew member's spacecraft; an empty list is every spacecraft. */
  crew?: Record<string, string[]>
  /** The first flight slot; spacecraft n flies in slot_base + n. */
  slot_base?: number
  /** Each spacecraft's slot, COSMOS targets and ground ports. */
  ports?: VehiclePorts[]
}

/** A run as a crew member sees it: status and clock, no logs, faults or truth. */
export interface CrewRun {
  id: string
  stem: string
  title: string | null
  created: string
  finished: string | null
  status: RunStatus
  phases: Partial<Record<RunStatus, string>>
  clock?: RunClock
  duration: number | null
  /** The spacecraft this crew member flies. */
  vehicles: string[]
  /** Each of those spacecraft's COSMOS target. */
  targets: Record<string, string>
  /** Each of those spacecraft's ground ports, without truth. */
  ports?: Record<string, Omit<GroundPorts, 'truth'>>
  graded: boolean
}

/** One objective as a crew member is briefed on it. */
export interface BriefedObjective {
  id: string
  description: string
  vehicle: string
  required: boolean
  weight: number
}

export interface Briefing extends CrewRun {
  objectives: BriefedObjective[]
}

/** An instructor delay override: a fixed one-way delay, or a light-time scale (0 = off). */
export interface DelayOverride {
  fixed_s?: number
  scale?: number
}

export interface Frame {
  camera: string
  name: string
  sim_time: number | null
}

export interface FrameIndex {
  cameras: Record<string, { count: number; frames: Frame[] }>
}

export interface FlightRecord {
  name: string
  flight: FlightSummary | null
  cameras: Record<string, number>
  /** Whether the record holds a flight track for the Visualize views. */
  track: boolean
}

/** A flight track (sim/track.py): its header, the time span recorded so far and its row count. */
export interface TrackSummary {
  header: TrackHeader | null
  span: [number, number] | null
  rows: number
  live: boolean
}

/** A ground-access change: the station-spacecraft pairs in view from `t`. */
export interface AccessEvent {
  t: number
  pairs: [number, number][]
}

/** What a reduced path asks for: positions in a frame, within a stated distance of every step. */
export interface PathQuery {
  frame: 'inertial' | 'fixed' | 'ric'
  ref: number
  since: number
  until: number
  /** Metres every recorded step may lie from the drawn line. */
  tol?: number
  /** Radians of that distance per metre from `eye`, for a perspective view. */
  angle?: number
  eye?: [number, number, number]
  /**
   * A camera following spacecraft `k` at `offset` (inertial axes, or east-north-up in the
   * fixed frame) from sim time `since` to `until`.
   */
  follow?: { k: number; offset: [number, number, number]; since: number; until: number }
}

export interface ServiceHealth {
  ok: boolean
  error?: string
  [fact: string]: unknown
}

export interface FlightSlot {
  slot: number
  vehicle: string | null
  stamp: string | null
  state: 'idle' | 'running' | 'restarting' | 'exited'
  boots: number
  apps: string[]
  computer: string
}

export interface SystemFacts {
  backend: string
  services: Record<string, ServiceHealth>
  flight_computers: { url: string; slots?: [number, number]; error?: string }[]
  slots: FlightSlot[]
  slot_count: number
  /** Every run in progress. */
  active_runs: RunRecord[]
  paths: { state: string }
}

export interface RegistryPart {
  name: string
  display: string
  bskforge_types: string[]
  fsw_apps: string[]
}

export interface Registry {
  parts: RegistryPart[]
  apps: { name: string; baseline: boolean; requires: string[] }[]
}

export interface LogLine {
  seq: number
  source: string
  line: string
}

export type Severity = 'info' | 'warning' | 'critical'

/** One line of a flight's debrief timeline; `t` is sim seconds from the start of the run. */
export interface TimelineEntry {
  id: number
  t: number
  vehicle: string | null
  category: string
  severity: Severity
  title: string
  detail: string
  /** Where it came from: `events`, `onboard`, `link`, `grade` or `samples`. */
  source: string
  /** `scenario` or `instructor`, for applied events. */
  by?: string
  objective?: string
}

/** One spacecraft's plotted quantities, a value or null per time. */
export interface DebriefSeries {
  t: number[]
  attitude_error_deg: (number | null)[]
  /** What the attitude error is measured from. */
  attitude_reference: string
  rate_dps: (number | null)[]
  wheel_rads: (number | null)[]
  wheels_rads: (number[] | null)[] | null
  battery_percent: (number | null)[]
  fcs_mode: (number | null)[]
  pointing_mode: (string | null)[]
  /** Norm of the total wheel momentum in the body frame [N m s]; absent from older records. */
  momentum_nms?: (number | null)[]
  /** `[start, end]` of each run of samples with fcs unloading the wheels. */
  unload_spans?: [number, number][]
  /** Each `[[telemetry.<vehicle>]]` set's items; null without sets. */
  modules?: Record<string, ModuleSeries> | null
}

/** One telemetry set from a module output: `field` or `field[i]` -> value per time. */
export interface ModuleSeries {
  /** `module.message` the set reads. */
  module: string
  items: Record<string, (number | null)[]>
  units: Record<string, string>
}

export interface DebriefLimit {
  /** `[red_low, yellow_low, yellow_high, red_high]`. */
  bounds: [number, number, number, number]
  label: string
  unit: string
  source: string
}

export interface FlightTimeline {
  flight?: string
  scenario?: string
  vehicles: string[]
  time_origin_s?: number
  span?: [number, number] | null
  entries: TimelineEntry[]
  grade?: Partial<GradeSummary> & { error?: string | null }
  series: Record<string, DebriefSeries>
  limits: Record<string, Record<string, DebriefLimit>>
  error?: string
}

/** What the model store read from a set: its files, geometry and size in metres. */
export interface ModelSummary {
  obj?: string
  /** The glTF the OBJ was converted from, kept in the set. */
  source?: string
  files?: Record<string, number>
  bytes?: number
  textures?: string[]
  vertices?: number
  faces?: number
  triangles?: number
  size_m?: [number, number, number]
  bounds_m?: { min: [number, number, number]; max: [number, number, number] }
}

/** A spacecraft model a scenario's `model_key` may name. */
export interface ModelEntry {
  name: string
  /** `mine` for uploads, `examples` for the render image's, `builtin` for scryer's own geometry. */
  library: 'mine' | 'examples' | 'builtin'
  writable: boolean
  sha256: string
  uploaded?: number
  summary: ModelSummary
  warnings?: string[]
}
