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

export type AskResult = {
  answer: string
  evidence: LogLine[]
  warnings: string[]
}

export type Run = {
  run_id: string
  started_at: string
  files: string[]
  lines: number
  pii_counts: Record<string, number>
}
// FastAPI explains errors in "detail" (a string for our own errors); show that to users.
async function errorFrom(r: Response): Promise<Error> {
  const data = await r.json().catch(() => null)
  const detail = typeof data?.detail === 'string' ? data.detail : `API returned ${r.status}`
  return new Error(detail)
}

async function get<T>(path: string, params: Record<string, string> = {}): Promise<T> {
  const qs = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) if (v) qs.set(k, v) // skip empty filters
  const query = qs.toString()
  const r = await fetch(`/api${path}${query ? `?${query}` : ''}`)
  if (!r.ok) throw await errorFrom(r)
  return r.json() as Promise<T>
}

async function post<T>(path: string, body: unknown): Promise<T> {
  const r = await fetch(`/api${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (!r.ok) throw await errorFrom(r)
  return r.json() as Promise<T>
}

export const api = {
  issues: () => get<Issue[]>('/issues'),
  logs: (f: { q: string; service: string; level: string }) =>
    get<LogLine[]>('/logs', { ...f, limit: '200' }),
  ask: (question: string) => post<AskResult>('/ask', { question }),
  runs: () => get<Run[]>('/runs'),
  flags: () => get<LogLine[]>('/flags'),
}

export type StreamEvent =
  | { type: 'evidence'; evidence: LogLine[] }
  | { type: 'token'; text: string }
  | { type: 'final'; answer: string; warnings: string[] }
  | { type: 'error'; message: string }

// EventSource can't send a POST body, so read the event stream from fetch instead.
export async function askStream(question: string, onEvent: (e: StreamEvent) => void) {
  const r = await fetch('/api/ask/stream', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ question }),
  })
  if (!r.ok || !r.body) throw await errorFrom(r)
  const reader = r.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    // Events end with a blank line; keep any incomplete event for the next chunk.
    const parts = buffer.split('\n\n')
    buffer = parts.pop() ?? ''
    for (const part of parts) {
      const line = part.split('\n').find((l) => l.startsWith('data: '))
      if (line) onEvent(JSON.parse(line.slice(6)) as StreamEvent)
    }
  }
}