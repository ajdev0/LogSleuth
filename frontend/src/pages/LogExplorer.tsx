import { useEffect, useState, type FormEvent } from 'react'
import { api, type LogLine } from '../api'
import Message from '../components/Message'

type Filters = { q: string; service: string; level: string }
const EMPTY: Filters = { q: '', service: '', level: '' }

const LEVEL_COLOR: Record<string, string> = {
  ERROR: 'text-red-300', FATAL: 'text-red-300', WARN: 'text-amber-300', INFO: 'text-blue-300',
}

// Show times in UTC so everyone on a team sees the same clock.
const utc = (ts: string | null) => (ts ? new Date(ts).toISOString().slice(11, 23) : '—')

export default function LogExplorer() {
  const [draft, setDraft] = useState<Filters>(EMPTY)     // what the user is typing
  const [filters, setFilters] = useState<Filters>(EMPTY) // what was last searched
  const [rows, setRows] = useState<LogLine[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    // If filters change again before this request returns, ignore the old answer,
    // so a slow earlier response can't overwrite newer results.
    let stale = false
    api.logs(filters)
      .then((r) => { if (!stale) setRows(r) })
      .catch((e) => { if (!stale) setError(String(e)) })
      .finally(() => { if (!stale) setLoading(false) })
    return () => { stale = true }
  }, [filters])

  function submit(e: FormEvent) {
    e.preventDefault()
    setLoading(true)
    setError(null)
    setFilters({ ...draft })
  }

  const input = 'h-10 rounded-lg border border-[#2F3542] bg-[#161A22] px-3 text-sm text-gray-100'

  return (
    <>
      <h1 className="text-2xl font-bold text-white">Log explorer</h1>
      <p className="mt-1 text-sm text-gray-400">Sensitive values are replaced with tokens before storage.</p>

      <form onSubmit={submit} className="mt-6 flex flex-wrap items-end gap-3">
        <label className="flex flex-1 basis-64 flex-col gap-1 text-xs text-gray-400">Search
          <input className={input} value={draft.q} placeholder="e.g. timeout"
                 onChange={(e) => setDraft({ ...draft, q: e.target.value })} />
        </label>
        <label className="flex flex-col gap-1 text-xs text-gray-400">Service
          <input className={input} value={draft.service} placeholder="any"
                 onChange={(e) => setDraft({ ...draft, service: e.target.value })} />
        </label>
        <label className="flex flex-col gap-1 text-xs text-gray-400">Level
          <select className={input} value={draft.level}
                  onChange={(e) => setDraft({ ...draft, level: e.target.value })}>
            <option value="">Any</option>
            <option>ERROR</option>
            <option>WARN</option>
            <option>INFO</option>
          </select>
        </label>
        <button type="submit"
                className="h-10 rounded-lg bg-blue-500 px-5 text-sm font-semibold text-white hover:bg-blue-400">
          Search
        </button>
      </form>

      {error && <p role="alert" className="mt-6 text-red-300">Could not load logs: {error}</p>}

      <div className="mt-6 overflow-x-auto rounded-xl border border-[#262B36] bg-[#161A22]">
        <table className="w-full min-w-[760px] text-left text-sm">
          <thead className="text-xs text-gray-400">
            <tr>
              <th className="px-3 py-3 font-medium">Time (UTC)</th>
              <th className="px-3 py-3 font-medium">Service</th>
              <th className="px-3 py-3 font-medium">Level</th>
              <th className="px-3 py-3 font-medium">Message</th>
            </tr>
          </thead>
          <tbody className="font-mono text-[13px]">
            {loading && (
              <tr><td colSpan={4} className="px-3 py-6 text-gray-400">Loading…</td></tr>
            )}
            {!loading && rows.length === 0 && !error && (
              <tr><td colSpan={4} className="px-3 py-6 text-gray-400">No matching lines.</td></tr>
            )}
            {!loading && rows.map((r, i) => (
              <tr key={i} className="border-t border-[#1F232D] align-top">
                <td className="whitespace-nowrap px-3 py-2 text-gray-400">{utc(r.ts)}</td>
                <td className="px-3 py-2">{r.service ?? '?'}</td>
                <td className={`px-3 py-2 font-medium ${LEVEL_COLOR[r.level ?? ''] ?? ''}`}>{r.level ?? '?'}</td>
                <td className="break-all px-3 py-2"><Message text={r.message} /></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  )
}
