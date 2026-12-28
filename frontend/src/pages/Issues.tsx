import { useEffect, useState } from 'react'
import { api, type Issue } from '../api'
import { useProject } from '../project'

export default function Issues() {
  const project = useProject()
  const [issues, setIssues] = useState<Issue[]>([])
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    api.issues(project).then(setIssues).catch((e) => setError(String(e)))
  }, [project])

  return (
    <>
      <h1 className="text-2xl font-bold text-white">Issues</h1>
      <p className="mt-1 text-sm text-gray-400">Similar log lines grouped into distinct problems</p>
      {error && <p role="alert" className="mt-6 text-red-300">Could not load issues: {error}</p>}
      <ul className="mt-6 space-y-3">
        {issues.map((i) => (
          <li key={`${i.level}-${i.template}`}
              className="rounded-xl border border-[#262B36] bg-[#161A22] p-4">
            <div className="flex flex-wrap gap-3 text-sm text-gray-400">
              <span className={i.level === 'ERROR' ? 'text-red-300' : 'text-amber-300'}>{i.level}</span>
              <span>{i.count} events</span>
              <span>{i.services.join(', ')}</span>
            </div>
            <code className="mt-2 block break-words text-gray-100">{i.template}</code>
          </li>
        ))}
      </ul>
    </>
  )
}
