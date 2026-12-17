import { requestMessage } from '../../i18n/requestError'
import { useTranslation } from '../../contexts/I18nContext'
import { useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { useQueryClient } from '@tanstack/react-query'
import { printers } from '../../api'
import { canDo } from '../../permissions'
import type { Printer } from '../../types'
import { parseServerDate } from '../../utils/shared'
import Button from '../ui/Button'
import Modal from '../ui/Modal'
import PrintOutcomePrompt from '../jobs/PrintOutcomePrompt'

type Props = { printer: Pick<Printer, 'id' | 'name' | 'nickname' | 'wait_for_plate_clear' | 'plate_clear' | 'plate_clear_confirmed_at' | 'last_print_outcome'> }

export default function PlateCleared({ printer }: Props) {
  const outcome = printer.last_print_outcome
  return <>
    <PlateControl printer={printer} />
    {outcome && <PrintOutcomePrompt printId={outcome.print_id} allowed={outcome.allowed}
      answer={outcome.answer && outcome.by && outcome.at ? { answer: outcome.answer, by: outcome.by, at: outcome.at } : null}
      reason={outcome.reason_label} />}
  </>
}

function PlateControl({ printer }: Props) {
  const { t, formatLocale } = useTranslation()
  const queryClient = useQueryClient()
  const [open, setOpen] = useState(false)
  const [confirmation, setConfirmation] = useState<Printer['plate_clear']>(null)
  const [pending, setPending] = useState(false)
  const [message, setMessage] = useState('')
  const pressing = useRef(false)
  const plate = printer.plate_clear
  const waiting = confirmation?.has_waiting_job || !!confirmation?.releases_job
  const name = printer.nickname || printer.name
  const at = printer.plate_clear_confirmed_at && parseServerDate(printer.plate_clear_confirmed_at)
  async function confirm() {
    if (pressing.current || !canDo('printers.edit') || !confirmation?.needed) return
    pressing.current = true
    setPending(true)
    setMessage('')
    try {
      const expected = waiting && !confirmation.releases_job
        ? { expected_has_waiting_job: true }
        : { expected_release_job_id: confirmation.releases_job?.id ?? null }
      const reply = await printers.plateCleared(printer.id, expected)
      setMessage(reply?.message || t('plate.unconfirmed'))
      setOpen(false)
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ['printers'] }),
        queryClient.invalidateQueries({ queryKey: ['printer'] }),
        queryClient.invalidateQueries({ queryKey: ['jobs'] }),
        queryClient.invalidateQueries({ queryKey: ['next-visit'] }),
      ])
    } catch (error) {
      setMessage(error instanceof Error ? requestMessage(error, t) ?? '' : t('plate.unconfirmed'))
      const refusal = error as { status?: number; detail?: { plate_clear?: Printer['plate_clear'] } }
      if (refusal?.status === 409 && refusal.detail?.plate_clear) {
        setConfirmation(refusal.detail.plate_clear)
        setOpen(true)
      } else {
        setOpen(false)
      }
    } finally {
      pressing.current = false
      setPending(false)
    }
  }
  if (!plate?.needed && !at && !message && !open) return null
  const [before, after] = t('plate.at').split('{time}')
  return <div className="min-w-0 space-y-2 p-3 break-words" onClick={event => event.stopPropagation()}>
    {plate?.needed ? <>
      <p>{t('plate.not_clear')}</p>
      {printer.wait_for_plate_clear && plate.has_waiting_job &&
        <p>{t('plate.waiting', { job: plate.releases_job?.name || t('plate.job') })}</p>}
      {canDo('printers.edit') && <Button disabled={pending} onClick={() => { setMessage(''); setConfirmation(plate); setOpen(true) }}>{t('plate.clear')}</Button>}
    </> : at && Number.isFinite(at.getTime()) && <p>{before}<time dateTime={printer.plate_clear_confirmed_at!}>{at.toLocaleString(formatLocale)}</time>{after}</p>}
    {message && !open && <p role="status">{message}</p>}
    {open && createPortal(<Modal closeLabel={t('common.close')} isOpen title={t('plate.clear')} size="sm" onClose={() => { if (!pressing.current) setOpen(false) }}>
      {message && <p role="status">{message}</p>}
      <p className="break-words">{t('plate.ask', { name })} {waiting
        ? t('plate.release', { job: confirmation?.releases_job?.name || t('plate.job') })
        : t('plate.none')}</p>
      <div className="mt-4 flex flex-wrap gap-2">
        <Button variant="secondary" disabled={pending} onClick={() => setOpen(false)}>{t('common.cancel')}</Button>
        <Button disabled={pending || !confirmation?.needed} onClick={confirm}>{waiting ? t('plate.confirm') : t('plate.clear')}</Button>
      </div>
    </Modal>, document.body)}
  </div>
}
