import { useState } from 'react'
import { canDo, getCurrentUser } from '../../permissions'
import type { SerialGroup } from '../../api/labelDesigns'
import Modal from '../ui/Modal'
import PrintLabelSheets from '../inventory/PrintLabelSheets'

export default function PieceSerials({ values, groups }: { values: string[]; groups?: SerialGroup[] }) {
  const [message, setMessage] = useState('')
  const [printing, setPrinting] = useState(false)
  if (!values.length) return null
  const user = getCurrentUser()
  const list = <ul className="break-all font-mono text-sm">{values.map(serial => <li key={serial}>{serial}</li>)}</ul>
  return <section aria-label="Piece serial numbers" className="min-w-0 space-y-1">
    {values.length > 12
      ? <details><summary className="break-all">{values.length} serial numbers · {values[0]} to {values[values.length - 1]}</summary>{list}</details>
      : <><h4>Serial numbers</h4>{list}</>}
    <button type="button" className="underline" onClick={async () => {
      try { await navigator.clipboard.writeText(values.join('\n')); setMessage('Copied serial numbers.') }
      catch { setMessage('Select the serial numbers to copy them.') }
    }}>Copy serial numbers</button>
    {!!groups?.length && canDo('jobs.traceability') && <>
      <button className="ml-3 underline" type="button" onClick={() => setPrinting(true)}>Print labels</button>
      {printing && <Modal isOpen onClose={() => setPrinting(false)} title="Print serial labels">
        <PrintLabelSheets subject="piece" groups={groups} audience={JSON.stringify([user?.id, user?.group_id, user?.role])} />
      </Modal>}
    </>}
    {message && <p role="status">{message}</p>}
  </section>
}
