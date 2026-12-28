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

export type Session = {
  email: string | null
  is_owner: boolean
  csrf_token: string | null
  projects: { name: string; role: string }[]
  needs_owner: boolean
}

// Sent with every change, so other sites can't act in the user's name. The login itself
// is a cookie that scripts can't read.
let csrfToken = ''
let onSignedOut = () => {}
export const whenSignedOut = (callback: () => void) => { onSignedOut = callback }

function remember(session: Session): Session {
  csrfToken = session.csrf_token ?? ''
  return session
}

const jsonHeaders = () => ({ 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken })

// FastAPI explains errors in "detail" (a string for our own errors); show that to users.
async function errorFrom(r: Response): Promise<Error> {
  // The session ended while the page was open. A wrong password is a 401 too, but
  // then the login page is already showing.
  if (r.status === 401 && !r.url.endsWith('/auth/login')) onSignedOut()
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
    headers: jsonHeaders(),
    body: JSON.stringify(body),
  })
  if (!r.ok) throw await errorFrom(r)
  return (r.status === 204 ? undefined : await r.json()) as T
}

// Every request about logs names its project; the backend checks the role each time.
const inProject = (project: string, path: string) =>
  `/projects/${encodeURIComponent(project)}${path}`

export const api = {
  session: () => get<Session>('/auth/session').then(remember),
  login: (email: string, password: string) =>
    post<Session>('/auth/login', { email, password }).then(remember),
  logout: () => post<void>('/auth/logout', {}),
  issues: (project: string) => get<Issue[]>(inProject(project, '/issues')),
  logs: (project: string, f: { q: string; service: string; level: string }) =>
    get<LogLine[]>(inProject(project, '/logs'), { ...f, limit: '200' }),
  ask: (project: string, question: string) =>
    post<AskResult>(inProject(project, '/ask'), { question }),
  runs: (project: string) => get<Run[]>(inProject(project, '/runs')),
  flags: (project: string) => get<LogLine[]>(inProject(project, '/flags')),
}

export type StreamEvent =
  | { type: 'evidence'; evidence: LogLine[] }
  | { type: 'token'; text: string }
  | { type: 'final'; answer: string; warnings: string[] }
  | { type: 'error'; message: string }

// EventSource can't send a POST body, so read the event stream from fetch instead.
export async function askStream(
  project: string, question: string, onEvent: (e: StreamEvent) => void,
) {
  const r = await fetch(`/api${inProject(project, '/ask/stream')}`, {
    method: 'POST',
    headers: jsonHeaders(),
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