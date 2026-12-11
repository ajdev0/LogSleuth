// Renders a log message with redaction tokens like <email:2568b9573c> highlighted,
// so users can see at a glance what was masked.
const TOKEN = /(<[a-z_]+:[0-9a-f]+>)/g

export default function Message({ text }: { text: string }) {
  // split() with a capture group keeps the tokens at odd positions.
  return (
    <>
      {text.split(TOKEN).map((part, i) =>
        i % 2 === 1 ? (
          <span key={i} title="Redacted value"
                className="rounded bg-amber-400/15 px-1 text-amber-300">{part}</span>
        ) : (
          part
        ),
      )}
    </>
  )
}
