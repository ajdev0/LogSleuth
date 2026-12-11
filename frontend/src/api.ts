// Typed client for the FastAPI backend. Types mirror the Pydantic models in api.py.
export type LogLine = {
  ts: string | null
  service: string | null
  level: string | null
  message: string
}

export type Issue = {
  template: string
  level: string
  count: number
  services: string[]
  first_seen: string | null
  last_seen: string | null
  sample: string
}

async function get<T>(path: string, params: Record<string, string> = {}): Promise<T> {
  const qs = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) if (v) qs.set(k, v) // skip empty filters
  const query = qs.toString()
  const r = await fetch(`/api${path}${query ? `?${query}` : ''}`)
  if (!r.ok) throw new Error(`API returned ${r.status} for ${path}`)
  return r.json() as Promise<T>
}

export const api = {
  issues: () => get<Issue[]>('/issues'),
  logs: (f: { q: string; service: string; level: string }) =>
    get<LogLine[]>('/logs', { ...f, limit: '200' }),
}
