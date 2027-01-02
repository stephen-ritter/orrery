import type { LaunchPlan } from '@/api/types'

/** Where the plan a run was launched with stands, in words. */
export function launchPlanText(plan: LaunchPlan): string {
  const name = `Plan ${plan.of} from before launch`
  if (plan.state === 'waiting') return `${name} is flown once the run is up.`
  if (plan.state === 'working') return `${name}: the run is held at its start while the burns are worked out.`
  if (plan.state === 'flying') return `${name} was sent to the run as ${plan.id}.`
  return `${name} was not flown: ${plan.error ?? 'no reason given'}.`
}

/** The run duration that holds a plan reaching `until`: the scenario's own, or longer. */
export function durationFor(declared: number | null, until: number | null): number {
  return Math.max(declared ?? (until === null ? 600 : 0), Math.ceil(until ?? 0))
}
