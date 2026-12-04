import { useState } from 'react'
import { serialSequences } from '../../api/serialSequences'
import type { Order } from '../../types/order'
import { orders } from '../../api/orders'
import { decodeLabelPart } from '../../utils/scanCodes'
import Modal from '../ui/Modal'
import CodeScanner from '../ui/CodeScanner'

function pieceCode(text: string) {
  const page = text.match(/^(?:https?:\/\/[^/?#]+)?(?:\/[^?#]*)?\/serials\/([^/?#]+)(?:[?#].*)?$/i)
  return page ? decodeLabelPart(page[1]) : text
}

function packingLines(items: Order['items']) {
  return items.map(item => ({
    id: item.id, label: item.product_name || 'Product #' + item.product_id, piecesNeeded: item.pieces_needed,
    count: item.packed_count ?? 0, serials: item.packed_serials ?? [],
  }))
}

export default function PackByScan({ order, onClose, onUpdated }: {
  order: Pick<Order, 'id' | 'order_number' | 'packing_org_id' | 'items'>
  onClose: () => void
  onUpdated?: (fresh?: Order) => void | Promise<void>
}) {
  const [lines, setLines] = useState(() => packingLines(order.items))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const org = order.packing_org_id

  async function refreshOrder(afterUndo = false) {
    try {
      const fresh = afterUndo ? await orders.get(order.id) : undefined
      if (fresh) setLines(packingLines(fresh.items))
      await onUpdated?.(fresh)
    } catch { setError('The packing change was saved. Reopen the order to refresh its totals.') }
  }

  async function pack(code: string) {
    setBusy(true); setError('')
    try {
      const result = await serialSequences.pack(pieceCode(code), order.id, org)
      setLines(previous => previous.map(line => line.id === result.packed.order_item_id
        ? { ...line, count: result.packed_count, piecesNeeded: result.pieces_needed,
          serials: [...line.serials.filter(s => s !== result.serial), result.serial] } : line))
      await refreshOrder()
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not pack this piece.'); return false }
    finally { setBusy(false) }
  }

  async function undo(serial: string) {
    setBusy(true); setError('')
    try {
      await serialSequences.unpack(serial, org, order.id)
      await refreshOrder(true)
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not unpack this piece.') }
    finally { setBusy(false) }
  }
  return <Modal isOpen className="[overflow-wrap:anywhere]" title={'Pack for order ' + (order.order_number || order.id)} onClose={onClose}>
    <div className="min-w-0 space-y-3 [overflow-wrap:anywhere]">
      <CodeScanner label="Piece serial" onCode={pack} disabled={busy} submitLabel="Pack piece" />
      {error && <p role="alert">{error}</p>}
      <div aria-live="polite">{lines.map(line => <section key={line.id} className="my-2">
        <h3 className="font-medium">{line.label}</h3><p>Packed {line.count} of {line.piecesNeeded} pieces</p>
        <ul>{line.serials.map(serial => <li key={serial}>{serial}{' '}
          <button type="button" className="underline" disabled={busy} onClick={() => undo(serial)}>Undo</button>
        </li>)}</ul>
      </section>)}</div>
      <button type="button" className="underline" onClick={onClose}>Done</button>
    </div>
  </Modal>
}
