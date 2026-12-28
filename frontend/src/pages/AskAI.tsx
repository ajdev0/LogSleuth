import { useEffect, useState, type FormEvent } from 'react'
import Markdown from 'react-markdown'
import { askStream, type LogLine } from '../api'
import Message from '../components/Message'
import { utc } from '../format'
import { useProject } from '../project'

const EXAMPLES = [
  'Why did checkout fail?',
  'When does the TLS certificate expire?',
  'Are email notifications working?',
]

// Turn [3] or [3, 7] into links that jump to the matching evidence line below.
function linkCitations(text: string): string {
  return text.replace(/\[(\d+(?:\s*,\s*\d+)*)\]/g, (_, nums: string) =>
    nums.split(/\s*,\s*/).map((n) => `[${n}](#ev-${n})`).join(''))
}

export default function AskAI() {
  const project = useProject()
  const [question, setQuestion] = useState('')
  const [answer, setAnswer] = useState('')
  const [evidence, setEvidence] = useState<LogLine[]>([])
  const [warnings, setWarnings] = useState<string[]>([])
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const [elapsed, setElapsed] = useState(0)

  // Ticks until the first words arrive, so a slow model load doesn't look broken.
  useEffect(() => {
    if (!loading) return
    const start = Date.now()
    const id = setInterval(() => setElapsed(Math.round((Date.now() - start) / 1000)), 1000)
    return () => clearInterval(id)
  }, [loading])

  async function submit(e: FormEvent) {
    e.preventDefault()
    const q = question.trim()
    if (q.length < 3) {
      setError('Type a question of at least 3 characters.')
      return
    }
    setLoading(true)
    setError(null)
    setAnswer('')
    setEvidence([])
    setWarnings([])
    setElapsed(0)
    try {
      await askStream(project, q, (ev) => {
        if (ev.type === 'evidence') setEvidence(ev.evidence)
        else if (ev.type === 'token') setAnswer((a) => a + ev.text)
        else if (ev.type === 'final') {
          setAnswer(ev.answer) // the guard-checked version replaces the streamed text
          setWarnings(ev.warnings)
        } else if (ev.type === 'error') setError(ev.message)
      })
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setLoading(false)
    }
  }

  const waiting = loading && !answer

  return (
    <div className="max-w-4xl">
      <h1 className="text-2xl font-bold text-white">Ask AI</h1>
      <p className="mt-1 text-sm text-gray-400">
        Answers come from a local model. Only redacted logs are used, and log text is treated as data.
      </p>

      <form onSubmit={submit} className="mt-6 flex flex-wrap items-end gap-3">
        <label className="flex flex-1 basis-80 flex-col gap-1 text-xs text-gray-400">
          Your question
          <input
            value={question}
            onChange={(e) => { setQuestion(e.target.value); setError(null) }}
            placeholder="e.g. Why did checkout fail?"
            maxLength={500}
            className="h-11 rounded-lg border border-[#2F3542] bg-[#161A22] px-3 text-sm text-gray-100"
          />
        </label>
        <button
          type="submit"
          disabled={loading}
          className="h-11 rounded-lg bg-blue-500 px-5 text-sm font-semibold text-white hover:bg-blue-400 disabled:opacity-50"
        >
          {loading ? 'Asking…' : 'Ask'}
        </button>
      </form>

      <div className="mt-3 flex flex-wrap gap-2">
        {EXAMPLES.map((q) => (
          <button key={q} type="button" onClick={() => setQuestion(q)}
                  className="rounded-full border border-[#2F3542] px-3 py-1 text-xs text-gray-300 hover:bg-[#161A22]">
            {q}
          </button>
        ))}
      </div>

      {waiting && (
        <p role="status" className="mt-6 text-sm text-gray-400">
          Thinking… {elapsed}s (the first answer can take a while as the model loads)
        </p>
      )}
      {error && <p role="alert" className="mt-6 text-red-300">{error}</p>}

      {answer && (
        <section aria-label="Answer" aria-busy={loading}
                 className="mt-6 rounded-xl border border-[#262B36] bg-[#161A22] p-5 text-[15px] leading-relaxed">
          {warnings.map((w) => (
            <p key={w} className="mb-3 rounded-lg border border-amber-400/30 bg-amber-400/10 px-3 py-2 text-sm text-amber-200">
              Warning: {w}
            </p>
          ))}
          {/* react-markdown never renders raw HTML, so model output can't inject scripts. */}
          <Markdown
            components={{
              p: (props) => <p className="mb-3" {...props} />,
              strong: (props) => <strong className="font-semibold text-white" {...props} />,
              ul: (props) => <ul className="mb-3 list-disc pl-5" {...props} />,
              ol: (props) => <ol className="mb-3 list-decimal pl-5" {...props} />,
              a: (props) => <a className="rounded bg-blue-500/20 px-1 text-blue-200 no-underline" {...props} />,
            }}
          >
            {linkCitations(answer)}
          </Markdown>
          {loading && <span className="text-gray-500" aria-hidden="true">▍</span>}
        </section>
      )}

      {evidence.length > 0 && (
        <>
          <h2 className="mt-8 text-base font-semibold text-white">Evidence lines</h2>
          <ol className="mt-3 space-y-2">
            {evidence.map((line, i) => (
              <li key={i} id={`ev-${i + 1}`}
                  className="rounded-lg border border-[#262B36] bg-[#161A22] px-3 py-2 font-mono text-[13px] target:border-blue-400 target:bg-[#1E2330]">
                <span className="mr-2 text-blue-300">[{i + 1}]</span>
                <span className="text-gray-400">{utc(line.ts)} {line.service} {line.level} </span>
                <span className="break-all"><Message text={line.message} /></span>
              </li>
            ))}
          </ol>
        </>
      )}
    </div>
  )
}
