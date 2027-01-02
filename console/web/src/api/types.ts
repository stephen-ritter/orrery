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

/** One payload field of a ground command; `length` counts an array's values. */
export interface CommandField {
  name: string
  type: 'uint' | 'int' | 'float' | 'text' | 'binary'
  length: number
  states: string[]
  help: string
}

/** A ground command a spacecraft's flight software takes. */
export interface GroundCommand {
  app: string
  packet: string
  fc: number
  /** The function code's name; empty for a packet with one command. */
  command: string
  fields: CommandField[]
}

/** A command the instructor sends to a flying run; `later` sets its `action` for a later time. */
export interface InstructorCommand {
  kind: 'fault' | 'clear' | 'link' | 'delay' | 'note' | 'uplink' | 'later' | 'cancel'
  vehicle?: string
  component?: string
  fault?: string
  value?: number | number[]
  app?: string
  mode?: LinkMode
  note?: string
  text?: string
  packet?: string
  fc?: number
  args?: Record<string, number | string | number[]>
  /** Simulated seconds from the start of the run. */
  at?: number
  /** Simulated seconds from the tick the command is taken. */
  in_s?: number
  action?: InstructorCommand
  id?: string
}

/** Whether a ground station reaches a spacecraft and which way its link passes. */
export interface LinkContact {
  access: boolean | null
  uplink: boolean
  downlink: boolean
}

/** A command the world applied, with the tick it applied at. */
export interface TimelineEvent {
  kind: string
  source: 'instructor' | 'scenario' | 'plan' | 'watchdog'
  args: Record<string, unknown>
  /** Absent when the command was refused as it fired. */
  result?: Record<string, unknown>
  refused?: string
  /** The id it waited under, for a command set for later. */
  queued?: string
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

/** A station pass a prediction finds; null at an edge of its window. */
export interface PredictedPass {
  station: string
  spacecraft: string
  aos: number | null
  los: number | null
}

/** A shadow interval a prediction finds; null at an edge of its window. */
export interface PredictedEclipse {
  spacecraft: string
  kind: 'penumbra' | 'umbra'
  entry: number | null
  exit: number | null
}

/** The closest two spacecraft come in a prediction's window. */
export interface PredictedApproach {
  a: string
  b: string
  t: number
  range_m: number
}

/** How a planned Δv is delivered (`sim/maneuvers.py`). */
export type ManeuverMethod = 'impulse' | 'thrusters' | 'point'

/** One planned Δv: who, at what run time, how much [m/s], in which frame, by which method. */
export interface Maneuver {
  spacecraft: string
  t: number
  dv_mps: [number, number, number]
  frame: 'ric' | 'inertial'
  method: ManeuverMethod
}

/** A maneuver as the copy flew it; a burn says why it ended. */
export interface FlownManeuver {
  spacecraft: string
  t: number
  method: ManeuverMethod
  planned_mps: number
  delivered_mps: number
  dv_N: [number, number, number]
  duration_s: number
  thrust_n?: number
  fuel_kg: number | null
  ended: 'complete' | 'fuel' | 'window' | 'limit'
}

/** One goal of a route (`sim/route.py`); times are run times, places the target's RIC frame. */
export type RouteGoal = { hold_s: number; gate: boolean } & (
  | { kind: 'waypoint'; around: string; position_m: [number, number, number]; t: number | null; hops?: number | null; corrections?: number }
  | { kind: 'phase'; around: string; in_track_m: number; revs: number; corrections?: number }
  | { kind: 'altitude'; altitude_m: number }
  | { kind: 'inclination'; inclination_deg: number }
)

/** Where one spacecraft is to be, for the world to work the burns out. */
export interface Route {
  spacecraft: string
  goals: RouteGoal[]
  method: ManeuverMethod
  depart_t: number | null
}

/** An arrival time a waypoint could have: its Δv, and whether the way there is safe. */
export interface RouteOption {
  t: number
  dv_mps: number
  /** Whether the way keeps the approach rules. */
  kept: boolean
  /** Whether a drift from each of its burns stays clear. */
  clear: boolean
}

/** A burn sized when it is due, from what the ground knows then (`sim/corrections.py`). */
export interface RouteCorrection {
  goal: number
  t: number
  /** A `departure` or `stop` is a planned burn; a `correction` is one of its own. */
  role: 'departure' | 'correction' | 'stop'
}

/** The miss that errors in the ground's knowledge alone make at a place, against what is allowed. */
export interface ForeseenMiss {
  miss_m: number
  /** How well the ground knows where the place is from the vehicle. */
  known_m: number
  allowed_m: number
  /** Null within what is allowed; `growth` is what corrections take out, `navigation` is not. */
  cause: 'growth' | 'navigation' | null
}

/** A route as its copy flew it: each goal's miss against what is allowed. */
export interface RouteResult {
  spacecraft: string
  goals: (RouteGoal & {
    arrive_t: number
    depart_t: number
    hops: number
    miss: number
    tolerance: number
    unit: 'm' | 'deg'
    met: boolean
    /** For a place, in a prediction from the estimate. */
    foreseen?: ForeseenMiss | null
  })[]
  /** Per maneuver, how many go/no-go holds come before it. */
  stages: number[]
  options: RouteOption[][]
  corrections?: RouteCorrection[]
  passes: number
  met: boolean
}

/** The rules between two spacecraft (`sim/approach.py`). */
export interface PairRules {
  spacecraft: string
  around: string
  zone_m: number | null
  approach: {
    axis: [number, number, number]
    frame: 'ric' | 'body'
    half_angle_deg: number
    radius_m: number
    length_m: number
    contact_m: number
    drift_s: number
    /** The fastest the range may close within each distance. */
    speed_limit?: { within_m: number; closing_mps: number }[]
  } | null
}

export type ApproachRule = 'keep_out' | 'corridor' | 'speed'

/** Where a prediction breaks its rules, and where a drift from it is not clear. */
export interface PredictedSafety {
  rules: PairRules[]
  violations: {
    rule: ApproachRule
    spacecraft: string
    around: string
    from: number
    until: number
    at: number
    value: number
    limit: number
    range_m: number
  }[]
  drift: { spacecraft: string; around: string; from: number; until: number; clear: boolean; nearest_m: number }[]
}

/** The burn an abort would fly now, or why there is none. */
export interface Retreat {
  spacecraft: string
  error?: string
  size_mps?: number
  dv_ric_mps?: [number, number, number]
  nearest_m?: number
}

/** How the live run stands by its approach rules at its newest tick. */
export interface LiveSafety {
  t: number
  pairs: (PairRules & {
    ric_m: [number, number, number]
    range_m: number
    closing_mps: number
    limit_mps: number | null
    in_corridor: boolean | null
    broken: ApproachRule[]
    drift: { clear: boolean; nearest_m: number; limit_m: number; enters_s: number | null; leaves: boolean }
    abort: Retreat
  })[]
}

/** A scenario opened for planning before launch: what flies, its rules and where it starts. */
export interface Draft {
  id: string
  scenario_id: string
  stem: string
  /** The scenario text its plans are made on. */
  text: string
  title: string | null
  vehicles: string[]
  pairs: (PairRules & { ric_m: [number, number, number] })[]
  t: number
}

/** What an abort did. */
export interface AbortResult {
  dropped: number
  stopped: boolean
  retreat: Retreat | null
  problem: string | null
}

/** One question of the go/no-go board; `ok` is null where the scenario gives no answer. */
export interface BoardLine {
  id: string
  label: string
  ok: boolean | null
  value: string
}

/** A route's hold in flight: open from `t`, and lost at `by` without a go. */
export interface Gate {
  goal: number
  t: number
  by: number
  state: 'waiting' | 'go' | 'no-go' | 'missed'
  board?: BoardLine[]
}

/** What a finished prediction found (`sim/predict.py`). */
export interface PredictionSummary {
  from: { tick: number; t: number }
  until: number
  horizon_s: number
  /** True when nothing commanded the copy. */
  coast: boolean
  /** The coast prediction a plan is compared with. */
  base?: string | null
  plan?: Maneuver[]
  maneuvers?: FlownManeuver[]
  /** Where the copy started: the truth, or what the ground knows (`ground`, by spacecraft). */
  start?: PredictionStart
  ground?: Record<string, GroundKnowledge>
  wall_s: number
  /** For a plan worked out from a route, how it meets its goals. */
  route?: RouteResult | null
  /** Null in a scenario without approach rules. */
  safety?: PredictedSafety | null
  passes: PredictedPass[]
  eclipses: PredictedEclipse[]
  closest: PredictedApproach[]
}

/** A forward prediction of a run: the world's copy of it, flown ahead from one tick. */
export interface Prediction {
  id: string
  state: 'running' | 'done' | 'failed'
  from: { tick: number; t: number }
  /** For a plan, the coast prediction whose snapshot it starts from. */
  base: string | null
  start?: PredictionStart
  plan: Maneuver[]
  /** The route the plan is worked out from, if it is. */
  route?: Route | null
  /** A plan flown on the live run: its burns scheduled as FCS commands, or withdrawn. */
  flight?: PlanFlight | null
  /** Many copies flown with what the ground may have wrong, if asked for (`sim/spread.py`). */
  spread?: Spread | null
  summary: PredictionSummary | null
  error: string | null
}

/** The median of a quantity over a spread's copies, and the range that holds 90% of them. */
export interface Share {
  p05: number
  p50: number
  p95: number
}

export interface Spread {
  state: 'running' | 'done' | 'failed'
  done: number
  copies: number
  found: SpreadFound | null
  error: string | null
}

export interface SpreadFound {
  copies: number
  seed: number
  wall_s: number
  /** How far each spacecraft ends from where the prediction puts it. */
  spacecraft: { spacecraft: string; end_miss_m: Share }[]
  /** Each pair at the prediction's closest approach `t`, `range_m` apart in the prediction. */
  pairs: {
    a: string
    b: string
    t: number
    range_m: number
    closest_m: Share & { min: number }
    closest_t: Share
    miss_m: Share
    miss_ric_m: [number, number, number][]
  }[]
  /** Copies in which `spacecraft` comes within `radius_m` of `around`. */
  keep_out: { around: string; radius_m: number; spacecraft: string; entered: number }[]
  /** What each burn delivers; `cut` copies ended it early. */
  maneuvers: { spacecraft: string; t: number; delivered_mps: Share; cut: number }[]
  /** How far the copies are from each of a route's places when it is reached. */
  goals?: { goal: number; t: number; miss_m: Share }[]
  /** Each correction burn: the copies that needed it, and its size in those. */
  corrections?: { goal: number; t: number; flown: number; size_mps: Share | null }[]
}

export type PredictionStart = 'truth' | 'estimate'

/** Where the ground's state of a spacecraft came from, and its numbers as multiples of the true ones. */
export interface GroundKnowledge {
  orbit: string
  attitude: string
  rate: string
  mass: number
  thrust: number
  isp: number
}

export interface FiredBurn {
  /** Null for a correction, which is not one of the plan's burns. */
  maneuver: number | null
  t: number
  refused: string | null
  force_n: number | null
  duration_s: number | null
  /** Set when the world sized it as it came due; all but a `correction` stand for the maneuver. */
  role?: RouteCorrection['role']
  goal?: number
  size_mps?: number | null
  /** How far off the arrival is by the plan. */
  miss_m?: number | null
  /** Why no burn was sent. */
  skipped?: string | null
  /** The part of the change to the plan its approach rules allow; 0 keeps the planned burn. */
  share?: number | null
  /** Why a planned burn was not resized. */
  problem?: string | null
}

export interface PlanFlight {
  /** `held` once a hold got a no-go or no call, `aborted` after an abort. */
  state: 'flying' | 'withdrawn' | 'held' | 'aborted'
  /** Run time the plan was committed. */
  t: number
  burns: { t: number; vehicle: string }[]
  withdrawn?: number
  gates?: Gate[]
  /** Burns the world has sent or refused, in run time. */
  fired?: FiredBurn[]
}

/** The live run less a plan at the live run's newest row; RIC in the planned vehicle's frame. */
export interface PlanDeviation {
  t: number
  spacecraft: {
    spacecraft: string
    range_m: number
    speed_mps: number
    ric_m: [number, number, number]
    /** With a spread: how far out in it the live run is, and whether where 99% of copies are. */
    sigmas?: number | null
    inside?: boolean | null
  }[]
}

/** A command an instructor set for a later time. */
export interface QueuedCommand {
  id: string
  at: number
  action: Record<string, unknown> & { kind: string }
  state: 'waiting' | 'fired' | 'refused' | 'cancelled'
}

export interface RunTimeline {
  events: TimelineEvent[]
  scheduled: ScheduledEvent[]
  queued?: QueuedCommand[]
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

/** The plan made before launch that a run flies (`control/launch_plan.py`). */
export interface LaunchPlan {
  /** Its id before launch. */
  of: string
  /** The run's own prediction, once it is worked out from the run's start. */
  id: string | null
  state: 'waiting' | 'working' | 'flying' | 'failed'
  error: string | null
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
  plan?: LaunchPlan | null
  clock?: RunClock
  /** Each spacecraft's instructor link mode, once one was set. */
  links?: Record<string, LinkMode>
  /** Each spacecraft's instructor delay override, once one was set. */
  delays?: Record<string, DelayOverride>
  /** Each spacecraft's one-way link delay in force [s], as the world last reported it. */
  link_delays?: Record<string, number>
  /** Each spacecraft's station access (null without a ground station) and open link directions. */
  contact?: Record<string, LinkContact>
  /** Each crew member's spacecraft; an empty list is every spacecraft. */
  crew?: Record<string, string[]>
  /** The first flight slot; spacecraft n flies in slot_base + n. */
  slot_base?: number
  /** Each spacecraft's slot, COSMOS targets and ground ports. */
  ports?: VehiclePorts[]
  /** Each pack spacecraft's devices, in mapping order. */
  devices?: Record<string, string[]>
}

/** A bus transaction's kind: `_in` runs driver to device, `_out` device to driver. */
export type DeviceTraceKind = 'serial_in' | 'serial_out' | 'i2c' | 'i2c_nak' | 'can_in' | 'can_out'

/** One line of a pack device trace: a transaction, or a count of records the flight image dropped. */
export interface DeviceTraceLine {
  /** The line's number in the trace; pages continue after it. */
  n: number
  t: number
  vehicle: string
  step: number
  device?: string
  kind?: DeviceTraceKind
  faulted?: boolean
  /** I2C: the 7- or 10-bit address, the bytes written and, for `i2c`, the bytes read, in hex. */
  address?: number
  write?: string
  read?: string
  /** CAN: the identifier. */
  id?: number
  /** Serial and CAN: the bytes, in hex. */
  data?: string
  dropped?: number
}

/** A page of a pack device trace and its counts. */
export interface DeviceTracePage {
  spacecraft: Record<string, string[]>
  /** Records and faulted records per spacecraft and device, over the whole trace. */
  summary: Record<string, Record<string, { records: number; faulted: number }>>
  dropped: number
  /** Lines matching the filter, over the whole trace. */
  matched: number
  records: DeviceTraceLine[]
  /** More matching lines follow this page. */
  more: boolean
}

/** What a device trace page holds. */
export interface DeviceTraceFilter {
  vehicle?: string
  device?: string
  kind?: DeviceTraceKind
  faulted?: boolean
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
  /** Whether a ground station reaches each of those spacecraft; null without a station. */
  access?: Record<string, boolean | null>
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

/** An installed mission pack: a manufacturer's flight software, flown with `[pack] <spacecraft> = "ref"`. */
export interface PackEntry {
  ref: string
  name: string
  version: string
  description: string
  /** Null in a pack of Basilisk modules alone, as are `cfs` and `flight_stamp`. */
  contract: number | null
  cfs: string | null
  /** The firmware store's stamp of the pack's flight image. */
  flight_stamp: string | null
  /** Basilisk extension wheels by file, with their sha256. */
  wheels: Record<string, string>
  models: string[]
  installed: number
  by: string
  counts: { wheel: number; thruster: number; rod: number }
  ground: { tlm_port: number; cmd_port: number; enable_output: { mid: number; code: number } | null } | null
}

/** An installed pack with its compiled link map. */
export interface PackDetail extends PackEntry {
  mapping: string | null
  warnings: string[]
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

/** What the MuJoCo model library shows of one model, from MuJoCo loading it. */
export interface MujocoSummary {
  bodies?: string[]
  geoms?: number
  /** Geoms the renderer draws: boxes, spheres, cylinders, capsules and ellipsoids. */
  drawn?: number
  joints?: string[]
  actuators?: string[]
  sites?: string[]
  size_m?: [number, number, number]
}

/** A MuJoCo model a `[[mujoco]]` scene flies, as `model = "<name>.xml"`. */
export interface MujocoEntry {
  name: string
  /** `mine` for uploads, `examples` for orrery's own. */
  library: 'mine' | 'examples'
  writable: boolean
  sha256: string
  uploaded?: number
  summary: MujocoSummary
  warnings?: string[]
}

/** One geom at the model's starting pose, in the model's world frame. */
export interface MujocoGeom {
  body: string
  type: string
  /** MuJoCo's size: radius, half-lengths or half-extents by type. */
  size: number[]
  position: [number, number, number]
  /** Unit quaternion (w, x, y, z) of the geom frame in the model frame. */
  quaternion: [number, number, number, number]
  rgba: [number, number, number, number]
  drawn: boolean
}

/** A MuJoCo model laid out at its starting pose, for the preview. */
export interface MujocoLayout {
  bodies: { name: string; parent: string; position: [number, number, number]; quaternion: [number, number, number, number] }[]
  geoms: MujocoGeom[]
  world_geoms?: string[]
}
