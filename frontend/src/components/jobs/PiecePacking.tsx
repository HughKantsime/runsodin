import { useState } from 'react'
import { Link } from 'react-router-dom'
import { serialSequences, type PieceRecord } from '../../api/serialSequences'
import { decodeLabelPart } from '../../utils/scanCodes'
import CodeScanner from '../ui/CodeScanner'

async function readOrder(text: string) {
  const tag = /^ODIN-ORDER-(\d+)$/i.exec(text)
  let id = tag?.[1]
  if (!id && /^(?:https?:\/\/|\/)/i.test(text)) {
    decodeLabelPart(text)
    const url = new URL(text, window.location.origin)
    id = url.searchParams.get('order') ?? undefined
    if (!/\/orders\/?$/.test(url.pathname) || !id || !/^\d+$/.test(id)) throw new Error('Scan an order tag or enter an order number.')
  }
  if (id) {
    if (!Number.isSafeInteger(Number(id)) || Number(id) < 1) throw new Error('This order tag has an invalid order ID.')
    return serialSequences.orderReference(Number(id))
  }
  return serialSequences.orderReference(text)
}

export default function PiecePacking({ record, org, canPack, onChange }: {
  record: PieceRecord; org?: number; canPack: boolean; onChange: (piece: PieceRecord) => void
}) {
  const [scanning, setScanning] = useState(false)
  const [destination, setDestination] = useState<{id: number; number: string} | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function confirm() {
    if (!destination) return
    setBusy(true); setError('')
    try {
      onChange(await serialSequences.pack(record.serial, destination.id, org))
      setScanning(false); setDestination(null)
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not pack this piece.'); setDestination(null) }
    finally { setBusy(false) }
  }
  async function undo() {
    setBusy(true); setError('')
    try { await serialSequences.unpack(record.serial, org, record.packed?.order_id); onChange({ ...record, packed: undefined }) }
    catch (e) { setError(e instanceof Error ? e.message : 'Could not unpack this piece.') }
    finally { setBusy(false) }
  }
  return <div className="min-w-0 space-y-3">
    {record.packed ? <div className="space-x-3">
      {record.packed.order_id ? <Link className="underline" to={'/orders?order=' + record.packed.order_id}>
        Packed for order {record.packed.order_number}
      </Link> : <span>Packed</span>}
      {canPack && record.packed.order_id && <button type="button" disabled={busy} className="underline" onClick={undo}>Undo</button>}
    </div> : canPack && (scanning ? <>
      {destination ? <button type="button" className="underline" disabled={busy} onClick={confirm}>Confirm packing for order {destination.number}</button> :
        <CodeScanner label="Order tag or order number" submitLabel="Find order" disabled={busy} onCode={async text => {
          setError(''); setBusy(true)
          try { const order = await readOrder(text); setDestination({ id: order.id, number: order.order_number || String(order.id) }) }
          catch (e) { setError(e instanceof Error ? e.message : 'Could not find the order.'); return false }
          finally { setBusy(false) }
        }} />}
      <button type="button" className="underline" disabled={busy} onClick={() => { setScanning(false); setDestination(null); setError('') }}>Cancel</button>
    </> : <button type="button" className="underline" onClick={() => setScanning(true)}>Pack for an order</button>)}
    {error && <p role="alert">{error}</p>}
  </div>
}
