/** What the instructor panel and the event timeline derive from a run's applied commands. */
import type {
  CommandField,
  GroundCommand,
  InstructorCommand,
  QueuedCommand,
  ScheduledEvent,
  TimelineEvent,
} from '@/api/types'

/** Active faults per vehicle and component, from the faults and clears applied in order. */
export function activeFaults(events: TimelineEvent[]): Record<string, Record<string, string[]>> {
  const out: Record<string, Record<string, Set<string>>> = {}
  for (const event of events) {
    if (event.refused) continue
    const vehicle = String(event.args.vehicle ?? '')
    const component = String(event.args.component ?? '')
    if (!vehicle || !component || component === 'fsw') continue
    const faults = ((out[vehicle] ??= {})[component] ??= new Set())
    if (event.kind === 'fault') faults.add(String(event.args.fault))
    else if (event.kind === 'clear') {
      const cleared = event.result?.cleared
      for (const fault of Array.isArray(cleared) ? cleared : []) faults.delete(String(fault))
    }
  }
  const result: Record<string, Record<string, string[]>> = {}
  for (const [vehicle, components] of Object.entries(out)) {
    for (const [component, faults] of Object.entries(components)) {
      if (faults.size) (result[vehicle] ??= {})[component] = [...faults].sort()
    }
  }
  return result
}

/** Parse a fault value typed by the instructor: one number, or three separated by spaces or commas. */
export function parseValue(text: string): number | number[] | null {
  const parts = text
    .split(/[\s,]+/)
    .map((p) => p.trim())
    .filter(Boolean)
  if (parts.length !== 1 && parts.length !== 3) return null
  const values = parts.map(Number)
  if (values.some((v) => !Number.isFinite(v))) return null
  return values.length === 1 ? values[0] : values
}

/** The fault command the panel sends. */
export function faultCommand(
  vehicle: string,
  component: string,
  fault: string,
  value: number | number[] | null,
  app: string | null,
): InstructorCommand {
  const command: InstructorCommand = { kind: 'fault', vehicle, component, fault }
  if (value !== null) command.value = value
  if (app) command.app = app
  return command
}

/** When a command applies: at the next tick, or later on the simulation clock. */
export interface When {
  mode: 'now' | 'in' | 'at'
  seconds: string
}

/** The command as it is sent: itself, or set for later; null when the time is not a number above 0. */
export function timed(command: InstructorCommand, when: When): InstructorCommand | null {
  if (when.mode === 'now') return command
  const seconds = when.seconds.trim() === '' ? NaN : Number(when.seconds)
  if (!Number.isFinite(seconds) || seconds <= 0) return null
  return { kind: 'later', [when.mode === 'in' ? 'in_s' : 'at']: seconds, action: command }
}

/** A ground command's name in a list: its packet, and its function code's name. */
export function commandLabel(command: GroundCommand): string {
  return command.command ? `${command.packet} ${command.command.replace(/Cmd$/, '')}` : command.packet
}

/** A field's value as typed; null when it does not read as what the field holds. */
export function fieldValue(field: CommandField, text: string): number | string | number[] | null {
  const typed = text.trim()
  if (field.states.length) return field.states.includes(typed) ? typed : null
  if (typed === '') return null
  if (field.type === 'text') return typed
  const values = typed.split(/[\s,]+/).filter(Boolean).map(Number)
  const whole = field.type === 'uint' || field.type === 'int'
  if (values.length !== field.length) return null
  if (values.some((v) => !Number.isFinite(v) || (whole && !Number.isInteger(v)) || (field.type === 'uint' && v < 0)))
    return null
  return field.length === 1 ? values[0] : values
}

/** The uplink that sends a ground command; null while a field is blank or misread. */
export function uplinkCommand(
  vehicle: string,
  command: GroundCommand,
  typed: Record<string, string>,
): InstructorCommand | null {
  const out: InstructorCommand = { kind: 'uplink', vehicle, packet: command.packet, fc: command.fc }
  const args: Record<string, number | string | number[]> = {}
  for (const field of command.fields) {
    const value = fieldValue(field, typed[field.name] ?? '')
    if (value === null) return null
    args[field.name] = value
  }
  return command.fields.length ? { ...out, args } : out
}

function words(args: Record<string, unknown>): string {
  return Object.entries(args)
    .filter(([key, value]) => key !== 'kind' && value !== '' && value !== undefined && value !== null)
    .map(([key, value]) => `${key} ${Array.isArray(value) ? value.join(' ') : String(value)}`)
    .join(' · ')
}

/** One line describing an applied command. */
export function describeEvent(event: TimelineEvent): string {
  return event.refused ? `${describeApplied(event)} (refused: ${event.refused})` : describeApplied(event)
}

function describeApplied(event: TimelineEvent): string {
  const { vehicle, component, fault, text, mode } = event.args as Record<string, unknown>
  if (event.kind === 'later') {
    const action = event.args.action as QueuedCommand['action']
    return `set for t=${event.result?.at ?? event.args.at} s: ${describeAction(action)}`
  }
  if (event.kind === 'uplink') return describeAction({ ...event.args, kind: 'uplink' })
  if (event.kind === 'note') return String(text ?? '')
  if (event.kind === 'link') return `${vehicle ?? 'all'} link ${mode}`
  if (event.kind === 'fault') {
    const value = event.args.value
    const app = event.args.app
    const size = value === undefined ? '' : ` ${Array.isArray(value) ? value.join(' ') : value}`
    return `${vehicle} ${component} ${fault}${size}${app ? ` ${app}` : ''}`
  }
  if (event.kind === 'clear') {
    const cleared = event.result?.cleared
    const what = Array.isArray(cleared) && cleared.length ? cleared.join(', ') : 'nothing active'
    return `${vehicle} ${component} cleared: ${what}`
  }
  return words(event.args)
}

/** One line describing what a command set for later does. */
export function describeAction(action: QueuedCommand['action']): string {
  if (action.kind !== 'uplink') return `${action.kind} ${words(action)}`
  const { vehicle, packet, fc, args } = action
  const fields = words((args ?? {}) as Record<string, unknown>)
  return `${vehicle} ${packet} fc ${fc ?? 0}${fields ? ` · ${fields}` : ''}`
}

/** One line describing when a scheduled event fires and what it does. */
export function describeScheduled(entry: ScheduledEvent): string {
  const when =
    entry.at !== undefined
      ? `at ${entry.at} s`
      : entry.when
        ? `when ${entry.when.vehicle} ${entry.when.field} ${entry.when.op} ${entry.when.value}`
        : ''
  return `${when}: ${entry.action.kind} ${words(entry.action)}`
}
