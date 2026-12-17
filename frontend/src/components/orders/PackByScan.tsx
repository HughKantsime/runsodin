import { useTranslation } from '../../contexts/I18nContext'
import { english } from '../../i18n/translate'
import { useState } from 'react'
import { serialSequences } from '../../api/serialSequences'
import type { Order } from '../../types/order'
import { orders } from '../../api/orders'
import { decodeLabelPart } from '../../utils/scanCodes'
import Modal from '../ui/Modal'
import CodeScanner from '../ui/CodeScanner'

function pieceCode(text: string, t = english) {
  const page = text.match(/^(?:https?:\/\/[^/?#]+)?(?:\/[^?#]*)?\/serials\/([^/?#]+)(?:[?#].*)?$/i)
  return page ? decodeLabelPart(page[1], t) : text
}

function packingLines(items: Order['items'], t = english) {
  return items.map(item => ({
    id: item.id, label: item.product_name || t('order.product_id', { product_id: item.product_id }), piecesNeeded: item.pieces_needed,
    count: item.packed_count ?? 0, serials: item.packed_serials ?? [],
  }))
}

export default function PackByScan({ order, onClose, onUpdated }: {
  order: Pick<Order, 'id' | 'order_number' | 'packing_org_id' | 'items'>
  onClose: () => void
  onUpdated?: (fresh?: Order) => void | Promise<void>
}) {
  const { t } = useTranslation()
  const [lines, setLines] = useState(() => packingLines(order.items, t))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const org = order.packing_org_id

  async function refreshOrder(afterUndo = false) {
    try {
      const fresh = afterUndo ? await orders.get(order.id) : undefined
      if (fresh) setLines(packingLines(fresh.items, t))
      await onUpdated?.(fresh)
    } catch { setError(t('outside.the_packing_change_was_saved')) }
  }

  async function pack(code: string) {
    setBusy(true); setError('')
    try {
      const result = await serialSequences.pack(pieceCode(code, t), order.id, org)
      setLines(previous => previous.map(line => line.id === result.packed.order_item_id
        ? { ...line, count: result.packed_count, piecesNeeded: result.pieces_needed,
          serials: [...line.serials.filter(s => s !== result.serial), result.serial] } : line))
      await refreshOrder()
    } catch (e) { setError(e instanceof Error ? e.message : t('piece.could_not_pack_this_piece')); return false }
    finally { setBusy(false) }
  }

  async function undo(serial: string) {
    setBusy(true); setError('')
    try {
      await serialSequences.unpack(serial, org, order.id)
      await refreshOrder(true)
    } catch (e) { setError(e instanceof Error ? e.message : t('piece.could_not_unpack_this_piece')) }
    finally { setBusy(false) }
  }
  return <Modal isOpen className="[overflow-wrap:anywhere]" title={t('order.pack_for', { id: order.order_number || order.id })} onClose={onClose}>
    <div className="min-w-0 space-y-3 [overflow-wrap:anywhere]">
      <CodeScanner label={t('outside.piece_serial')} onCode={pack} disabled={busy} submitLabel={t('outside.pack_piece')} />
      {error && <p role="alert">{error}</p>}
      <div aria-live="polite">{lines.map(line => <section key={line.id} className="my-2">
        <h3 className="font-medium">{line.label}</h3><p>{t('order.packed', { packed: line.count, count: line.piecesNeeded })}</p>
        <ul>{line.serials.map(serial => <li key={serial}>{serial}{' '}
          <button type="button" className="underline" disabled={busy} onClick={() => undo(serial)}>{t('piece.undo')}</button>
        </li>)}</ul>
      </section>)}</div>
      <button type="button" className="underline" onClick={onClose}>{t('common.done')}</button>
    </div>
  </Modal>
}
