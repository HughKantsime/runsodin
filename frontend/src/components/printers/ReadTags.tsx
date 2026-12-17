import { requestMessage } from '../../i18n/requestError'
import { useTranslation } from '../../contexts/I18nContext'
import { useId, useState } from 'react'
import { fetchAPI } from '../../api/client'
import { canDo } from '../../permissions'
import { controlActivity } from '../../utils/printControl'
import { amsSlotGroup, isRackPrinter, printActivity, type ReportedState } from '../../utils/shared'

export type TagPrinter = ReportedState & {
  id: number
  model?: string | null
  machine_type?: string | null
  unidentified_rack?: boolean
  org_write_allowed?: boolean
  shared?: boolean
  filament_slots?: { slot_number: number; reported_by_printer?: boolean }[]
}

export default function ReadTags({ printer, single = false }: { printer: TagPrinter; single?: boolean }) {
  const { t } = useTranslation()
  const [selected, setSelected] = useState<number>()
  const [pending, setPending] = useState(false)
  const [message, setMessage] = useState('')
  const status = useId()
  if (printer.api_type !== 'bambu' || isRackPrinter(printer) || printer.unidentified_rack || printer.shared ||
      printer.org_write_allowed === false || !canDo('printers.edit')) return null

  const slots = (printer.filament_slots ?? []).filter(s => s.reported_by_printer !== false && amsSlotGroup(s.slot_number))
  if (!slots.length) return null
  const number = slots.find(s => s.slot_number === selected)?.slot_number ?? slots[0].slot_number
  const activity = controlActivity(printer) ?? printActivity(printer)
  const reason = activity === 'printing' ? t('tags.printing') : activity === 'paused' ? t('tags.paused') : ''

  async function read() {
    if (pending || reason || !canDo('printers.edit')) return
    setPending(true)
    setMessage('')
    try {
      const reply = await fetchAPI<{ message: string }>(`/printers/${printer.id}/ams/refresh`, {
        method: 'POST', quiet: true, ...(single && { body: JSON.stringify({ slot_number: number }) }),
      })
      setMessage(reply?.message || t('tags.failed'))
    } catch (error) {
      setMessage(error instanceof Error ? requestMessage(error, t) ?? '' : t('tags.no_reply'))
    } finally {
      setPending(false)
    }
  }

  return <div className="flex flex-wrap items-center gap-x-2 min-w-0 max-w-full text-sm">
    {single && <label className="max-w-full">{t('tags.spool')}
      <select className="ml-2 min-h-11 max-w-full rounded bg-[var(--brand-input-bg)] px-2"
        value={number} disabled={pending} onChange={event => { setSelected(Number(event.target.value)); setMessage('') }}>
        {slots.map(({ slot_number }) => <option key={slot_number} value={slot_number}>
          {t('slot.name', { number: slot_number })} · {amsSlotGroup(slot_number, t)?.label}
        </option>)}
      </select>
    </label>}
    <button type="button" className="min-h-11 px-3 rounded-md text-sm bg-[var(--brand-input-bg)] hover:brightness-110 disabled:opacity-60"
      disabled={pending || !!reason} aria-describedby={status} onClick={read}>
      {single ? t('tags.read') : t('tags.all')}
    </button>
    <div id={status} role="status" className="basis-full text-sm [overflow-wrap:anywhere]">
      {reason && <p>{reason}</p>}
      {pending ? <p>{t('detail.wait')}</p> : message && <p>{message}</p>}
    </div>
  </div>
}
