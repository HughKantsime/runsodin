import { useTranslation } from '../../contexts/I18nContext'
import { english } from '../../i18n/translate'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { serialSequences, type PieceRecord } from '../../api/serialSequences'
import { decodeLabelPart } from '../../utils/scanCodes'
import CodeScanner from '../ui/CodeScanner'

async function readOrder(text: string, t = english) {
  const tag = /^ODIN-ORDER-(\d+)$/i.exec(text)
  let id = tag?.[1]
  if (!id && /^(?:https?:\/\/|\/)/i.test(text)) {
    decodeLabelPart(text, t)
    const url = new URL(text, window.location.origin)
    id = url.searchParams.get('order') ?? undefined
    if (!/\/orders\/?$/.test(url.pathname) || !id || !/^\d+$/.test(id)) throw new Error(t('piece.scan_an_order_tag_or'))
  }
  if (id) {
    if (!Number.isSafeInteger(Number(id)) || Number(id) < 1) throw new Error(t('piece.this_order_tag_has_an'))
    return serialSequences.orderReference(Number(id))
  }
  return serialSequences.orderReference(text)
}

export default function PiecePacking({ record, org, canPack, onChange }: {
  record: PieceRecord; org?: number; canPack: boolean; onChange: (piece: PieceRecord) => void
}) {
  const { t } = useTranslation()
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
    } catch (e) { setError(e instanceof Error ? e.message : t('piece.could_not_pack_this_piece')); setDestination(null) }
    finally { setBusy(false) }
  }
  async function undo() {
    setBusy(true); setError('')
    try { await serialSequences.unpack(record.serial, org, record.packed?.order_id); onChange({ ...record, packed: undefined }) }
    catch (e) { setError(e instanceof Error ? e.message : t('piece.could_not_unpack_this_piece')) }
    finally { setBusy(false) }
  }
  return <div className="min-w-0 space-y-3">
    {record.packed ? <div className="space-x-3">
      {record.packed.order_id ? <Link className="underline" to={'/orders?order=' + record.packed.order_id}>
        {t('piece.packed_for_order', { order_number: record.packed.order_number })}
      </Link> : <span>{t('piece.packed')}</span>}
      {canPack && record.packed.order_id && <button type="button" disabled={busy} className="underline" onClick={undo}>{t('piece.undo')}</button>}
    </div> : canPack && (scanning ? <>
      {destination ? <button type="button" className="underline" disabled={busy} onClick={confirm}>{t('piece.confirm_packing_for_order', { number: destination.number })}</button> :
        <CodeScanner label={t('piece.order_tag_or_order_number')} submitLabel={t('piece.find_order')} disabled={busy} onCode={async text => {
          setError(''); setBusy(true)
          try { const order = await readOrder(text, t); setDestination({ id: order.id, number: order.order_number || String(order.id) }) }
          catch (e) { setError(e instanceof Error ? e.message : t('piece.could_not_find_the_order')); return false }
          finally { setBusy(false) }
        }} />}
      <button type="button" className="underline" disabled={busy} onClick={() => { setScanning(false); setDestination(null); setError('') }}>{t('common.cancel')}</button>
    </> : <button type="button" className="underline" onClick={() => setScanning(true)}>{t('piece.pack_for_an_order')}</button>)}
    {error && <p role="alert">{error}</p>}
  </div>
}
