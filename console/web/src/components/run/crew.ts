/** A run's crew: user name to the spacecraft they fly; an empty list is every spacecraft. */
export type Crew = Record<string, string[]>

/**
 * Parse `ada:chief bob` into a crew. Each entry is `NAME` or `NAME:a,b`, as the CLI's
 * `--crew` takes it; entries are separated by spaces, semicolons or new lines.
 */
export function parseCrew(text: string, vehicles: string[]): { crew: Crew; error: string | null } {
  const crew: Crew = {}
  for (const entry of text.split(/[\s;]+/).filter(Boolean)) {
    const [user, chosen = '', extra] = entry.split(':')
    if (!user || extra !== undefined) return { crew, error: `${entry} is not NAME or NAME:vehicle,vehicle` }
    const names = chosen.split(',').filter(Boolean)
    const unknown = names.filter((n) => !vehicles.includes(n))
    if (unknown.length) return { crew, error: `${user}: no spacecraft ${unknown.join(', ')} in this scenario` }
    crew[user] = [...new Set([...(crew[user] ?? []), ...names])]
  }
  return { crew, error: null }
}

/** Write a crew back as the text parseCrew reads. */
export function formatCrew(crew: Crew | undefined): string {
  return Object.entries(crew ?? {})
    .map(([user, names]) => (names.length ? `${user}:${names.join(',')}` : user))
    .join(' ')
}
