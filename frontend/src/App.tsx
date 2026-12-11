import { useEffect, useState } from 'react'

// Mirrors IssueOut in the backend's api.py.
type Issue = {
  template: string
  level: string
  count: number
  services: string[]
  last_seen: string | null
}

export default function App() {
  const [issues, setIssues] = useState<Issue[]>([])
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    fetch('/api/issues')
      .then((r) => {
        if (!r.ok) throw new Error(`API returned ${r.status}`)
        return r.json()
      })
      .then(setIssues)
      .catch((e) => setError(String(e)))
  }, [])

  return (
    <main className="min-h-screen bg-[#0F1115] p-8 font-sans text-gray-200">
      <h1 className="text-2xl font-bold text-white">LogSleuth</h1>
      <p className="mt-1 text-gray-400">Issues from your redacted logs</p>

      {error && <p className="mt-6 text-red-300">Could not load issues: {error}</p>}

      <ul className="mt-6 space-y-3">
        {issues.map((i) => (
          <li key={`${i.level}-${i.template}`}
              className="rounded-xl border border-[#262B36] bg-[#161A22] p-4">
            <div className="flex gap-3 text-sm text-gray-400">
              <span className={i.level === 'ERROR' ? 'text-red-300' : 'text-amber-300'}>
                {i.level}
              </span>
              <span>{i.count} events</span>
              <span>{i.services.join(', ')}</span>
            </div>
            <code className="mt-2 block text-gray-100">{i.template}</code>
          </li>
        ))}
      </ul>
    </main>
  )
}