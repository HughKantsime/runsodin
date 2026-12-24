import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { archives } from '../../api'
import { Button } from '../../components/ui'
import { useTranslation } from '../../contexts/I18nContext'
import { requestMessage } from '../../i18n/requestError'
import type { Archive } from '../../types'
import { formatDate } from '../../utils/shared'

const field = 'block min-h-11 w-full min-w-0 rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-input-bg)] p-2'
const action = 'min-h-11 max-w-full whitespace-normal break-words'

export default function FilamentCorrection({ id, onRefresh }: { id: number; onRefresh: (archive: Archive) => void }) {
  const { t, formatLocale } = useTranslation()
  const client = useQueryClient()
  const [editing, setEditing] = useState(false)
  const [grams, setGrams] = useState<Record<number, string>>({})
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const preview = useQuery({
    queryKey: ['filament-correction', id], queryFn: () => archives.filamentCorrection(id),
    retry: false, refetchOnMount: 'always',
  })
  const lines = preview.data?.spools ?? []
  const corrected = lines.filter(line => line.correction)
  const editable = lines.filter(line => line.can_correct)
  const undoReason = corrected.find(line => line.correction?.undo_reason)?.correction?.undo_reason
  const value = (spool: number) => Number(grams[spool]?.trim().replace(',', '.'))
  const invalid = editable.some(line => grams[line.spool_id]?.trim() &&
    !(value(line.spool_id) >= 0 && value(line.spool_id) <= line.grams_recorded))
  const changed = editable.filter(line => grams[line.spool_id]?.trim() && value(line.spool_id) < line.grams_recorded)
  const ready = !invalid && changed.length > 0 && note.trim().length > 0 && !busy && !preview.isFetching

  function reset() {
    setEditing(false)
    setGrams({})
    setNote('')
    setError('')
  }

  async function save(undo: boolean) {
    if (busy || (!undo && !ready)) return
    setBusy(true)
    setError('')
    let saved = false
    try {
      if (undo) await archives.undoFilamentCorrection(id)
      else await archives.correctFilament(id, {
        spools: changed.map(({ spool_id }) => ({ spool_id, grams_used: value(spool_id) })), note: note.trim(),
      })
      saved = true
      reset()
      await Promise.all(['archives', 'archive-compare', 'spools', 'spool-history', 'job-cost', 'jobs', 'printers', 'maintenance']
        .map(key => client.invalidateQueries({ queryKey: [key] })))
      onRefresh(await archives.get(id))
    } catch (err) {
      setError(saved || !(err instanceof Error) ? t('archive.reload_this_print_before_trying_again') : requestMessage(err, t))
    } finally {
      await preview.refetch()
      setBusy(false)
    }
  }

  if (preview.isError) return <div className="mb-3 text-sm" role="alert">
    {t('archive.correction_load_failed')} <Button className={action} onClick={() => preview.refetch()}>{t('common.retry')}</Button>
  </div>
  if (!lines.length) return null
  return <section aria-label={t('archive.correct_filament')} className="mb-4 min-w-0 space-y-2 break-words text-sm">
    {error && <p role="alert">{error}</p>}
    {corrected.length > 0 ? <>
      <div role="status">
        {corrected.map(({ spool_id, correction }) => correction && <div key={spool_id}>
          <p className="font-medium">{t('archive.correction_spool', { spool_id })}</p>
          <p>{t('archive.corrected_by', { by: correction.by || t('archive.correction_operator'),
            time: formatDate(correction.at, formatLocale), from: correction.grams_recorded, to: correction.grams_corrected })}</p>
          {!correction.balance_changed && <p>{t('archive.balance_kept')}</p>}
        </div>)}
      </div>
      {undoReason ? <p>{undoReason}</p> :
        <Button className={action} variant="secondary" disabled={busy || preview.isFetching} onClick={() => save(true)}>{t('piece.undo')}</Button>}
    </> : !editable.length ? <p>{preview.data?.reason || lines[0].reason}</p> : !editing ?
      <Button className={action} variant="secondary" disabled={busy || preview.isFetching} onClick={() => setEditing(true)}>{t('archive.correct_filament')}</Button> :
      <form className="min-w-0 space-y-3 rounded-md border border-[var(--brand-card-border)] p-3"
        onSubmit={event => { event.preventDefault(); void save(false) }}>
        <p>{t('archive.correction_guide')}</p>
        {lines.map(line => <div key={line.spool_id}>
          <p>{t('archive.recorded_spool', { spool_id: line.spool_id, grams: line.grams_recorded })}</p>
          {line.can_correct ? <label className="block">{t('archive.corrected_grams', { spool_id: line.spool_id })}
            <input className={field} inputMode="decimal" disabled={busy} value={grams[line.spool_id] ?? ''}
              onChange={event => setGrams({ ...grams, [line.spool_id]: event.target.value })} />
          </label> : <p>{line.reason}</p>}
        </div>)}
        {invalid && <p role="alert">{t('archive.correction_bounds')}</p>}
        {editable.length === lines.length && <Button type="button" variant="secondary" className={action} disabled={busy}
          onClick={() => setGrams(Object.fromEntries(editable.map(line => [line.spool_id, '0'])))}>{t('archive.no_material')}</Button>}
        <label className="block">{t('archive.correction_note')}
          <textarea className={field} required maxLength={1000} disabled={busy} value={note} onChange={event => setNote(event.target.value)} />
        </label>
        <div className="flex flex-wrap gap-2">
          <Button type="submit" className={action} loading={busy} disabled={!ready}>{t('archive.save_correction')}</Button>
          <Button type="button" className={action} variant="secondary" disabled={busy} onClick={reset}>{t('common.cancel')}</Button>
        </div>
      </form>}
  </section>
}
