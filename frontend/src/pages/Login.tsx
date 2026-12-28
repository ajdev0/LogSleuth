import { useState, type FormEvent } from 'react'
import { api, type Session } from '../api'

type Props = {
  session: Session | null // null until the backend has answered
  notice: string
  onRetry: () => void
  onLogin: (session: Session) => void
}

const input = 'mt-1 h-11 w-full rounded-lg border border-[#2F3542] bg-[#0F1115] px-3 text-sm text-gray-100'
const button = 'mt-6 h-11 w-full rounded-lg bg-blue-600 text-sm font-semibold text-white hover:bg-blue-500 disabled:opacity-50'
const command = 'mt-2 whitespace-pre-wrap rounded-lg bg-[#0B0D11] p-3 text-[13px] text-gray-200'

export default function Login({ session, notice, onRetry, onLogin }: Props) {
  let content = <p className="mt-4 text-sm text-gray-400">Loading…</p>
  if (session?.needs_owner) content = <FirstAccount onRetry={onRetry} />
  // Without HTTPS the browser would drop the login cookie, and signing in would seem to do nothing.
  else if (session && !window.isSecureContext) content = <NeedsHttps />
  else if (session) content = <Form onLogin={onLogin} />
  else if (notice) content = <button type="button" onClick={onRetry} className={button}>Try again</button>

  return (
    <main className="flex min-h-screen items-center justify-center bg-[#0F1115] p-6 font-sans text-gray-200">
      <div className="w-full max-w-sm rounded-xl border border-[#262B36] bg-[#161A22] p-6">
        <h1 className="text-xl font-bold text-white">LogSleuth</h1>
        {notice && <p role="status" className="mt-3 text-sm text-amber-200">{notice}</p>}
        {content}
      </div>
    </main>
  )
}

function Form({ onLogin }: { onLogin: (session: Session) => void }) {
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  async function submit(e: FormEvent) {
    e.preventDefault()
    setBusy(true)
    setError('')
    try {
      onLogin(await api.login(email, password))
    } catch (err) {
      setPassword('')
      setError(err instanceof Error ? err.message : String(err))
      setBusy(false)
    }
  }

  return (
    <form onSubmit={submit} className="mt-5">
      <label className="block text-sm text-gray-300">
        Email
        <input type="email" required autoFocus autoComplete="username" className={input}
               value={email} onChange={(e) => setEmail(e.target.value)} />
      </label>
      <label className="mt-4 block text-sm text-gray-300">
        Password
        <input type="password" required autoComplete="current-password" className={input}
               value={password} onChange={(e) => setPassword(e.target.value)} />
      </label>
      {error && <p role="alert" className="mt-4 text-sm text-red-300">{error}</p>}
      <button type="submit" disabled={busy} className={button}>{busy ? 'Signing in…' : 'Sign in'}</button>
    </form>
  )
}

function FirstAccount({ onRetry }: { onRetry: () => void }) {
  return (
    <div className="mt-4 text-sm text-gray-300">
      <p>There is no account yet. Create the owner account in a terminal:</p>
      <p className="mt-4 text-gray-400">With Docker</p>
      <pre className={command}>docker compose exec backend logsleuth create-owner</pre>
      <p className="mt-4 text-gray-400">Without Docker, in the backend folder</p>
      <pre className={command}>uv run --env-file .env logsleuth create-owner</pre>
      <button type="button" onClick={onRetry} className={button}>Check again</button>
    </div>
  )
}

function NeedsHttps() {
  return (
    <p className="mt-4 text-sm text-gray-300">
      Signing in from another computer needs a secure address, one that starts with https://.
      On the computer that runs LogSleuth, open it as http://localhost instead.
    </p>
  )
}
