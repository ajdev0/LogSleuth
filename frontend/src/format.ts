// Shared display helpers.

// Times in UTC, so everyone on a team reads the same clock during an incident.
export const utc = (ts: string | null) => (ts ? new Date(ts).toISOString().slice(11, 23) : '—')

// Full date and time in UTC, e.g. "2026-12-12 01:20:05 UTC".
export const utcDateTime = (ts: string) =>
  `${new Date(ts).toISOString().replace('T', ' ').slice(0, 19)} UTC`
