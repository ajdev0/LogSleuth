// Shared display helpers.

// Times in UTC, so everyone on a team reads the same clock during an incident.
export const utc = (ts: string | null) => (ts ? new Date(ts).toISOString().slice(11, 23) : '—')
