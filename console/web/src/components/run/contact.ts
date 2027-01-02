/** What a spacecraft's link state says to someone watching the run. */
import type { LinkContact } from '@/api/types'

export interface ContactState {
  label: string
  tone: string
  /** Why nothing passes, when nothing does. */
  reason: string | null
}

/** A spacecraft's contact in words; null before its link emulator reports. */
export function contactState(contact: LinkContact | undefined): ContactState | null {
  if (!contact) return null
  if (contact.uplink && contact.downlink) return { label: 'in contact', tone: 'badge-success', reason: null }
  if (contact.uplink) return { label: 'commands only', tone: 'badge-warning', reason: null }
  if (contact.downlink) return { label: 'telemetry only', tone: 'badge-warning', reason: null }
  const reason = contact.access === false ? 'no ground station in view' : 'the link is blocked'
  return { label: 'out of contact', tone: 'badge-danger', reason }
}
