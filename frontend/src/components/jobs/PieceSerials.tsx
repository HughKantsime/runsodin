import { useTranslation } from '../../contexts/I18nContext'
import { useState } from 'react'
import { canDo, getCurrentUser } from '../../permissions'
import type { SerialGroup } from '../../api/labelDesigns'
import Modal from '../ui/Modal'
import PrintLabelSheets from '../inventory/PrintLabelSheets'

export default function PieceSerials({ values, groups }: { values: string[]; groups?: SerialGroup[] }) {
  const { t } = useTranslation()
  const [message, setMessage] = useState('')
  const [printing, setPrinting] = useState(false)
  if (!values.length) return null
  const user = getCurrentUser()
  const list = <ul className="break-all font-mono text-sm">{values.map(serial => <li key={serial}>{serial}</li>)}</ul>
  return <section aria-label={t('piece.piece_serial_numbers')} className="min-w-0 space-y-1">
    {values.length > 12
      ? <details><summary className="break-all">{t('piece.range', { length: values.length, other: values[0], detail: values[values.length - 1] })}</summary>{list}</details>
      : <><h4>{t('piece.serial_numbers')}</h4>{list}</>}
    <button type="button" className="underline" onClick={async () => {
      try { await navigator.clipboard.writeText(values.join('\n')); setMessage(t('piece.copied_serial_numbers')) }
      catch { setMessage(t('piece.select_the_serial_numbers_to')) }
    }}>{t('piece.copy_serial_numbers')}</button>
    {!!groups?.length && canDo('jobs.traceability') && <>
      <button className="ml-3 underline" type="button" onClick={() => setPrinting(true)}>{t('spools.print')}</button>
      {printing && <Modal isOpen onClose={() => setPrinting(false)} title={t('piece.print_serial_labels')}>
        <PrintLabelSheets subject="piece" groups={groups} audience={JSON.stringify([user?.id, user?.group_id, user?.role])} />
      </Modal>}
    </>}
    {message && <p role="status">{message}</p>}
  </section>
}
