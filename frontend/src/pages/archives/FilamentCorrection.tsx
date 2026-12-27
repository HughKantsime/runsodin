import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { archives } from '../../api'
import type { ApiError } from '../../api/client'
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
  const formatGrams = new Intl.NumberFormat(t.locale, { maximumFractionDigits: 2, useGrouping: false }).format
  const formatLimit = new Intl.NumberFormat(t.locale, { maximumFractionDigits: 6, useGrouping: false }).format
  const errors: Record<number, string> = {}
  const changed: { spool_id: number; grams_used: number }[] = []
  for (const { spool_id, minimum_g, grams_recorded } of editable) {
    const raw = grams[spool_id]
    if (!raw) continue
    const amount = Number(raw.replace(',', '.'))
    if (!/^\d+(?:[.,]\d+)?$/.test(raw) || !Number.isFinite(amount)) {
      errors[spool_id] = t('archive.correction_decimal')
    } else if (amount < minimum_g || amount >= grams_recorded) {
      errors[spool_id] = t('archive.correction_bounds', { minimum: formatLimit(minimum_g), recorded: formatLimit(grams_recorded) })
    } else {
      changed.push({ spool_id, grams_used: amount })
    }
  }
  const ready = !Object.keys(errors).length && changed.length > 0 && note.trim().length > 0 && !busy && !preview.isFetching && !preview.isError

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
      else await archives.correctFilament(id, { spools: changed, note: note.trim() })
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

  if (preview.isError && (preview.error as ApiError).status === 409) {
    return <p className="mb-4 break-words text-sm text-[var(--brand-text-muted)]">{requestMessage(preview.error, t)}</p>
  }
  if (!lines.length && !preview.isError) return null
  return <section aria-label={t('archive.correct_filament')} className="mb-4 min-w-0 space-y-2 break-words text-sm">
    {error && <p role="alert">{error}</p>}
    {preview.isError && <div role="alert">
      {t('archive.correction_load_failed')} <Button className={action} onClick={() => preview.refetch()}>{t('common.retry')}</Button>
    </div>}
    {corrected.length > 0 ? <>
      <div role="status">
        {corrected.map(({ spool_id, correction }) => correction && <div key={spool_id}>
          <p className="font-medium">{t('archive.correction_spool', { spool_id })}</p>
          {Number.isFinite(correction.grams_corrected) && <p>{t('archive.corrected_by', { by: correction.by || t('archive.correction_operator'),
            time: formatDate(correction.at, formatLocale), from: formatGrams(correction.grams_recorded), to: formatGrams(correction.grams_corrected) })}</p>}
          {!correction.balance_changed && <p>{t('archive.balance_kept')}</p>}
        </div>)}
      </div>
      {undoReason ? <p>{undoReason}</p> :
        <Button className={action} variant="secondary" disabled={busy || preview.isFetching || preview.isError} onClick={() => save(true)}>{t('piece.undo')}</Button>}
    </> : !editable.length ? lines.map(line => <div key={line.spool_id}>
      <p className="font-medium">{t('archive.correction_spool', { spool_id: line.spool_id })}</p>
      <p>{line.reason || preview.data?.reason}</p>
    </div>) : !editing ?
      <Button className={action} variant="secondary" disabled={busy || preview.isFetching} onClick={() => setEditing(true)}>{t('archive.correct_filament')}</Button> :
      <form className="min-w-0 space-y-3 rounded-md border border-[var(--brand-card-border)] p-3"
        onSubmit={event => { event.preventDefault(); void save(false) }}>
        <p>{t('archive.correction_guide')}</p>
        {lines.map(line => <div key={line.spool_id}>
          <p>{Number.isFinite(line.grams_recorded)
            ? t('archive.recorded_spool', { spool_id: line.spool_id, grams: formatGrams(line.grams_recorded) })
            : t('archive.correction_spool', { spool_id: line.spool_id })}</p>
          {line.can_correct ? <label className="block">{t('archive.corrected_grams', { spool_id: line.spool_id })}
            <input className={field} inputMode="decimal" disabled={busy} value={grams[line.spool_id] ?? ''}
              aria-invalid={!!errors[line.spool_id]} aria-describedby={errors[line.spool_id] ? `grams-${id}-${line.spool_id}` : undefined}
              onChange={event => setGrams({ ...grams, [line.spool_id]: event.target.value })} />
          </label> : <p>{line.reason}</p>}
          {errors[line.spool_id] && <p role="alert" id={`grams-${id}-${line.spool_id}`}>{errors[line.spool_id]}</p>}
        </div>)}
        {lines.every(line => line.can_correct && line.minimum_g === 0) && <Button type="button" variant="secondary" className={action} disabled={busy}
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
