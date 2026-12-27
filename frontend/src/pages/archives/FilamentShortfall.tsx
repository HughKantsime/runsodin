import { useEffect, useRef, useState } from 'react'
import { archives } from '../../api'
import { Button, Input, Modal } from '../../components/ui'
import { useTranslation } from '../../contexts/I18nContext'
import { refusalMessage } from '../../i18n/accountingCause'
import type { Archive } from '../../types'

export type ShortfallProps = { archive: Archive; onCommitted: () => void; onSaved: (value: Archive) => void; onClose: (reload: boolean) => void }

export function useShortfallAction({ archive, onCommitted, onSaved, onClose }: ShortfallProps) {
  const { t } = useTranslation()
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [reload, setReload] = useState(false)
  const alert = useRef<HTMLParagraphElement>(null)
  // The pressed button is disabled after a refusal: give the message the focus it lost.
  useEffect(() => { if (error) alert.current?.focus() }, [error])
  const grams = new Intl.NumberFormat(t.locale, { maximumFractionDigits: 6, useGrouping: false })
  const close = () => onClose(reload)
  const submit = async (action: () => Promise<unknown>) => {
    if (busy || reload) return
    setBusy(true)
    setError('')
    let committed = false
    try {
      await action()
      committed = true
      onCommitted()
      onSaved(await archives.get(archive.id))
    } catch (err) {
      const status = (err as { status?: number })?.status
      setReload(committed || !status || status === 409)
      setError(committed ? t('archive.filament_was_settled_but_the_updated')
        : !status ? t('archive.odin_could_not_confirm_the_result')
        : (err instanceof Error && refusalMessage(err, t)) || t('archive.could_not_settle_filament_reload_this'))
    } finally {
      setBusy(false)
    }
  }

  return { note, setNote, busy, error, reload, alert, grams, close, submit }
}

export default function FilamentShortfall(props: ShortfallProps) {
  const { t } = useTranslation()
  const { archive } = props
  const { note, setNote, busy, error, reload, alert, grams, close, submit } = useShortfallAction(props)
  const save = () => submit(() => archives.acceptFilamentShortfall(archive.id, note))
  return <Modal isOpen onClose={close} closeDisabled={busy} title={t('archive.keep_as_recorded')}>
    <div className="min-w-0 space-y-3 text-sm [overflow-wrap:anywhere]">
      {archive.consumption?.map((item, i) => item.spool_id != null && <p key={i}>{t('archive.shortfall_line', {
        spool_id: item.spool_id, grams: item.grams_used == null ? '—' : grams.format(item.grams_used),
        shortfall: grams.format(item.inventory_shortfall_g ?? 0),
      })}</p>)}
      <p>{t('archive.keep_as_recorded_explanation')}</p>
      <Input label={t('failure.note')} className="min-h-11 min-w-0 max-w-full" maxLength={200} disabled={busy || reload}
        value={note} onChange={e => setNote(e.target.value)} />
      {error && <p ref={alert} tabIndex={-1} role="alert">{error}</p>}
      <div className="flex flex-wrap gap-2">
        <Button variant="secondary" className="min-h-11" disabled={busy} onClick={close}>{t('common.cancel')}</Button>
        <Button className="min-h-11" disabled={busy || reload} onClick={save}>{t('archive.keep_as_recorded')}</Button>
      </div>
    </div>
  </Modal>
}
