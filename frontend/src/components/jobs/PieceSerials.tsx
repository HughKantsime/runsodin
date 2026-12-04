import { useState } from 'react'

export default function PieceSerials({ values }: { values: string[] }) {
  const [message, setMessage] = useState('')
  if (!values.length) return null
  const list = <ul className="break-all font-mono text-sm">{values.map(serial => <li key={serial}>{serial}</li>)}</ul>
  return <section aria-label="Piece serial numbers" className="min-w-0 space-y-1">
    {values.length > 12
      ? <details><summary className="break-all">{values.length} serial numbers · {values[0]} to {values[values.length - 1]}</summary>{list}</details>
      : <><h4>Serial numbers</h4>{list}</>}
    <button type="button" className="underline" onClick={async () => {
      try { await navigator.clipboard.writeText(values.join('\n')); setMessage('Copied serial numbers.') }
      catch { setMessage('Select the serial numbers to copy them.') }
    }}>Copy serial numbers</button>
    {message && <p role="status">{message}</p>}
  </section>
}
