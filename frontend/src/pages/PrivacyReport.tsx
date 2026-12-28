import { useEffect, useState } from 'react'
import { api, type LogLine, type Run } from '../api'
import Message from '../components/Message'
import { utc, utcDateTime } from '../format'
import { useProject } from '../project'

const LABELS: Record<string, string> = {
  email: 'Email address',
  geo: 'Location (GPS)',
  ip: 'IP address',
  credit_card: 'Credit card',
  phone: 'Phone number',
  national_id: 'National ID',
  jwt: 'JWT token',
  api_key: 'API key',
}

const total = (counts: Record<string, number>) =>
  Object.values(counts).reduce((a, b) => a + b, 0)

export default function PrivacyReport() {
  const project = useProject()
  const [runs, setRuns] = useState<Run[] | null>(null)
  const [flags, setFlags] = useState<LogLine[]>([])
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    // Both requests run in parallel; the page waits for both.
    Promise.all([api.runs(project), api.flags(project)])
      .then(([r, f]) => { setRuns(r); setFlags(f) })
      .catch((e) => setError(String(e)))
  }, [project])

  if (error) return <p role="alert" className="text-red-300">Could not load the report: {error}</p>
  if (!runs) return <p className="text-gray-400">Loading…</p>

  const latest = runs[0]
  if (!latest) {
    return (
      <>
        <h1 className="text-2xl font-bold text-white">Privacy Report</h1>
        <p className="mt-4 text-gray-400">No ingest runs yet. Run <code>logsleuth ingest</code> first.</p>
      </>
    )
  }

  const rows = Object.entries(latest.pii_counts).sort((a, b) => b[1] - a[1])
  const masked = total(latest.pii_counts)
  const biggest = rows[0]?.[1] ?? 1
  const card = 'rounded-xl border border-[#262B36] bg-[#161A22] p-5'

  return (
    <div className="max-w-5xl">
      <h1 className="text-2xl font-bold text-white">Privacy Report</h1>
      <p className="mt-1 text-sm text-gray-400">
        Latest ingest: {utcDateTime(latest.started_at)} · run {latest.run_id}
      </p>

      <p className="mt-6 rounded-xl border border-emerald-400/30 bg-emerald-400/10 px-4 py-3 text-sm text-emerald-100">
        Sensitive values are replaced with tokens before storage, so raw values are never
        written to the database or sent to the model.
      </p>

      <div className="mt-6 grid grid-cols-[repeat(auto-fit,minmax(180px,1fr))] gap-4">
        <div className={card}>
          <div className="text-sm text-gray-400">Lines processed</div>
          <div className="mt-1 text-2xl font-bold text-white">{latest.lines.toLocaleString()}</div>
        </div>
        <div className={card}>
          <div className="text-sm text-gray-400">Sensitive values masked</div>
          <div className="mt-1 text-2xl font-bold text-amber-300">{masked.toLocaleString()}</div>
        </div>
        <div className={card}>
          <div className="text-sm text-gray-400">Files</div>
          <div className="mt-1 text-2xl font-bold text-white">{latest.files.length}</div>
        </div>
        <div className={card}>
          <div className="text-sm text-gray-400">Injection attempts flagged</div>
          <div className={`mt-1 text-2xl font-bold ${flags.length ? 'text-red-300' : 'text-white'}`}>
            {flags.length}
          </div>
        </div>
      </div>

      <section className={`${card} mt-6`}>
        <h2 className="text-base font-semibold text-white">What was masked</h2>
        <table className="mt-3 w-full text-sm">
          <thead className="text-left text-xs text-gray-400">
            <tr><th className="py-2 font-medium">Type</th><th className="py-2 font-medium">Count</th><th className="w-1/2 py-2 font-medium"><span className="sr-only">Share</span></th></tr>
          </thead>
          <tbody>
            {rows.map(([kind, count]) => (
              <tr key={kind} className="border-t border-[#1F232D]">
                <td className="py-2">{LABELS[kind] ?? kind}</td>
                <td className="py-2 tabular-nums">{count.toLocaleString()}</td>
                <td className="py-2">
                  <div className="h-2 rounded bg-amber-400/70" style={{ width: `${(count / biggest) * 100}%` }} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      <section className={`${card} mt-6`}>
        <h2 className="text-base font-semibold text-white">Flagged for review</h2>
        <p className="mt-1 text-sm text-gray-400">
          Lines that look like attempts to manipulate the AI. They are passed to the model only as untrusted data.
        </p>
        {flags.length === 0 && <p className="mt-3 text-sm text-gray-400">Nothing flagged.</p>}
        <ul className="mt-3 space-y-2">
          {flags.map((f, i) => (
            <li key={i} className="rounded-lg border border-red-400/30 bg-red-400/5 px-3 py-2 font-mono text-[13px]">
              <span className="text-gray-400">{utc(f.ts)} {f.service} {f.level} </span>
              <span className="break-all"><Message text={f.message} /></span>
            </li>
          ))}
        </ul>
      </section>

      {runs.length > 1 && (
        <section className={`${card} mt-6`}>
          <h2 className="text-base font-semibold text-white">Previous runs</h2>
          <table className="mt-3 w-full text-sm">
            <thead className="text-left text-xs text-gray-400">
              <tr><th className="py-2 font-medium">When</th><th className="py-2 font-medium">Lines</th><th className="py-2 font-medium">Masked</th></tr>
            </thead>
            <tbody>
              {runs.slice(1).map((r) => (
                <tr key={r.run_id} className="border-t border-[#1F232D]">
                  <td className="py-2">{utcDateTime(r.started_at)}</td>
                  <td className="py-2 tabular-nums">{r.lines.toLocaleString()}</td>
                  <td className="py-2 tabular-nums">{total(r.pii_counts).toLocaleString()}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
    </div>
  )
}
