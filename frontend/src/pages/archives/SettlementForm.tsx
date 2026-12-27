import { requestMessage } from '../../i18n/requestError'
import { causeText } from '../../i18n/accountingCause'
import type { Translate } from '../../i18n/translate'
import { useTranslation } from '../../contexts/I18nContext'
import { useEffect, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { archives, spools } from '../../api'
import type { Archive, NoDeduction, SettlementPreview } from '../../types'
import { Button } from '../../components/ui'
import CheckTarget from '../../components/ui/CheckTarget'
import { formatDate } from '../../utils/shared'

export function deductionOptions(t: Translate): [NoDeduction, string][] {
  return [
    ['nothing_extruded', t('archive.no_further_deduction_nothing_was_extruded')],
    ['recorded_by_hand', t('archive.no_further_deduction_recorded_by_hand')],
    ['spool_not_tracked', t('archive.no_further_deduction_spool_is_not')],
    ['balance_already_updated', t('archive.no_further_deduction_balance_already_updated')],
  ]
}
const inputClass = 'min-h-11 min-w-0 w-full max-w-full rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-input-bg)] p-2'

type Props = { id: number; onBusy: (busy: boolean) => void; onCancel: () => void } & (
  | { queue?: undefined; onRefresh: (archive: Archive | null) => void; onSaved: (archive: Archive) => void }
  | { queue: true; onSettled: () => void }
)

export default function SettlementForm(props: Props) {
  const { id, queue, onCancel, onBusy } = props
  const { t, formatLocale } = useTranslation()
  const queryClient = useQueryClient()
  const [entries, setEntries] = useState<{ spool: string; grams: string }[]>([])
  const [initialized, setInitialized] = useState(false)
  const [reason, setReason] = useState<NoDeduction | ''>('')
  const [reviewed, setReviewed] = useState<Record<number, 'yes' | 'no'>>({})
  const [overrides, setOverrides] = useState<number[]>([])
  const [note, setNote] = useState('')
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  const [uncertain, setUncertain] = useState(false)
  const selectedIds = entries.map(e => Number(e.spool)).filter(Boolean)
  const result = useQuery({
    queryKey: ['filament-settlement', id, selectedIds], queryFn: () => archives.settlementPreview(id, selectedIds),
    retry: false, placeholderData: previous => previous, refetchOnMount: queue ? 'always' : true,
  })
  const options = useQuery({ queryKey: ['settlement-spools'], queryFn: () => spools.list(), retry: false })
  // A previously visited print may have had its balance updated since selection.
  const loadingPreview = result.isLoading || (queue && !initialized && result.isFetching)
  // On the queue page never start from a cached preview when the fresh read failed.
  const data = loadingPreview || (queue && !initialized && result.isError) ? undefined : result.data
  const cause = causeText(t, data?.cause)
  useEffect(() => {
    if (!data || initialized) return
    const grouped = new Map<number, { spool: string; grams: number | null }>()
    for (const item of data.suggested) {
      const grams = item.grams
      const previous = grouped.get(item.spool_id)
      grouped.set(item.spool_id, { spool: String(item.spool_id), grams: grams == null ? (previous?.grams ?? null) : (previous?.grams ?? 0) + grams })
    }
    const grams = data.grams.measured ?? data.grams.sliced_estimate
    const initial = [...grouped.values()].map(row => ({ spool: row.spool, grams: row.grams == null ? '' : row.grams.toFixed(1) }))
    setEntries(initial.length ? initial : [{ spool: '', grams: grams == null ? '' : grams.toFixed(1) }])
    const updated = queue ? data.balance_set_after_print.length > 0 : grouped.size > 0 &&
      [...grouped.keys()].every(id => data.balance_set_after_print.some(row => row.spool_id === id && !row.how.startsWith('unknown_')))
    setReason(data.prior_usage ? 'accept_existing' : updated ? 'balance_already_updated' : '')
    setInitialized(true)
  }, [data, initialized, queue])
  const later = data?.balance_set_after_print.filter(row => selectedIds.includes(row.spool_id)) || []
  const gramsValue = (value: string) => Number(value.trim().replace(',', '.'))

  const save = async () => {
    if (!data || saving || saved) return
    onBusy(true); setSaving(true); setError('')
    let committed = false
    try {
      const finalReason = data.prior_usage ? 'accept_existing' : reason
      await archives.settleFilament(id, {
        entries: finalReason ? [] : entries.map(e => ({ spool_id: Number(e.spool), grams: gramsValue(e.grams) })),
        counted_usage_ids: data.manual_usage.filter(row => reviewed[row.usage_id] === 'yes').map(row => row.usage_id),
        separate_usage_ids: data.manual_usage.filter(row => reviewed[row.usage_id] === 'no').map(row => row.usage_id),
        no_deduction: finalReason || null, note, deduct_despite_later_balance: finalReason ? [] : overrides.filter(id => selectedIds.includes(id)),
      })
      committed = true; setSaved(true)
      await Promise.all(['archives', 'archive-accounting-summary', 'settlement-queue', 'settlement-spools']
        .map(key => queryClient.invalidateQueries({ queryKey: [key] })))
      if ('onSettled' in props) props.onSettled()
      else props.onSaved(await archives.get(id))
    } catch (err) {
      if (committed) setError(t('archive.filament_was_settled_but_the_updated'))
      else {
        const network = !(err as { status?: number })?.status
        setUncertain(network)
        setError(network ? t('archive.odin_could_not_confirm_the_result') : err instanceof Error ? requestMessage(err, t) : t('archive.could_not_settle_filament_reload_this'))
        if ('onSettled' in props) {
          const detail = (err as { detail?: { code?: string; message?: string } })?.detail
          if (detail?.code && detail.message) setError(`${detail.code} · ${detail.message}`)
          return
        }
        await result.refetch()
        try { props.onRefresh(await archives.get(id)) } catch { setUncertain(true); props.onRefresh(null) }
        await queryClient.invalidateQueries({ queryKey: ['archives'] })
        await queryClient.invalidateQueries({ queryKey: ['archive-accounting-summary'] })
      }
    } finally { setSaving(false); onBusy(false) }
  }
  const completeReview = data?.manual_usage.every(row => reviewed[row.usage_id])
  const countedWithoutEntries = !data?.prior_usage && reason && data?.manual_usage.some(row => reviewed[row.usage_id] === 'yes')
  const validation = !completeReview ? t('archive.say_yes_or_no_for_every')
    : countedWithoutEntries ? t('archive.counted_manual_use_needs_a_spool')
    : !data?.prior_usage && !reason ? options.isLoading ? t('archive.loading_spools')
    : options.isError ? t('archive.the_spool_list_could_not_be')
    : entries.some(e => !options.data?.some(spool => String(spool.id) === e.spool)) ? t('archive.choose_an_available_spool_for_every')
    : new Set(selectedIds).size !== selectedIds.length ? t('archive.choose_each_spool_only_once_combine')
    : entries.some(e => !Number.isFinite(gramsValue(e.grams)) || gramsValue(e.grams) <= 0 || gramsValue(e.grams) > 10000) ? t('archive.enter_grams_greater_than_zero_and')
    : later.some(row => !overrides.includes(row.spool_id)) ? t('archive.review_each_later_balance_remove_that') : '' : ''
  if (saved && 'onSaved' in props) return <section className="mb-4 space-y-2" aria-label={t('archive.filament_settled')}><p role="status">{t('archive.filament_settled_2')}</p>{error && <p role="alert">{error}</p>}<Button onClick={async () => {
    try { props.onSaved(await archives.get(id)) } catch { setError(t('archive.the_updated_archive_could_not_be')) }
  }}>{t('archive.refresh_archive')}</Button></section>
  return <section aria-label={t('archive.settle_filament')} className="mb-4 space-y-3 rounded-md border border-amber-500/40 p-3 text-sm">

    {loadingPreview ? <p role="status">{t('archive.loading_filament_details')}</p> : result.isError ? <p role="alert">{t('archive.could_not_load_filament_details')} <button onClick={() => result.refetch()}>{t('common.retry')}</button></p> : data && <>
      {!queue && <><p>{cause.title}</p><p>{cause.next}</p></>}
      {!data.settleable ? <p role="alert">{data.not_settleable}</p> : <>
        {data.job_id == null && <p>{t('archive.manual_use_cannot_be_matched_to')}</p>}
        {data.prior_usage ? <p>{t('archive.keep_the_existing_deduction')}</p> : <>
          <label className="block">{t('archive.deduction')}<select className={inputClass} value={reason} onChange={e => { setReason(e.target.value as NoDeduction | ''); if (queue) setOverrides([]) }}>
            <option value="">{t('archive.deduct_filament')}</option>{deductionOptions(t).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select></label>
          {!reason && <>
            {options.isError && <p role="alert">{t('archive.could_not_load_spools')} <button onClick={() => options.refetch()}>{t('common.retry')}</button></p>}
            {entries.map((entry, index) => <div key={index} className="grid grid-cols-2 gap-2">
              <label className="min-w-0">{t('archive.spool_number', { number: index + 1 })}<select className={inputClass} value={entry.spool} onChange={e => setEntries(entries.map((row, i) => i === index ? { ...row, spool: e.target.value } : row))}>
                <option value="">{t('spoolTag.choose')}</option>{(options.data || []).map(spool => <option key={spool.id} value={spool.id}>#{spool.id} {spool.filament_brand} {spool.filament_name}{spool.color_name ? ` · ${spool.color_name}` : ''}</option>)}
              </select></label>
              <label className="min-w-0">{t('archive.grams_number', { number: index + 1 })}<input className={inputClass} type="text" inputMode="decimal" value={entry.grams} onChange={e => setEntries(entries.map((row, i) => i === index ? { ...row, grams: e.target.value } : row))} /></label>
              {!queue && data.suggested.filter(item => String(item.spool_id) === entry.spool && item.ams_reading_g != null)
                .filter((item, i, all) => all.findIndex(other => other.slot_number === item.slot_number) === i)
                .map(item => <p key={item.slot_number} className="col-span-2 text-[var(--brand-text-secondary)]">
                  {item.slot_number != null && <>{t('settle_queue.slot', { number: item.slot_number })} · </>}
                  {t('spools.ams', { amount: ` ${item.ams_reading_g!.toLocaleString(formatLocale)} g` })}
                </p>)}
              {entries.length > 1 && <Button variant="secondary" onClick={() => setEntries(entries.filter((_, i) => i !== index))}>{t('archive.remove_spool_number', { number: index + 1 })}</Button>}
            </div>)}
            {entries.length < 16 && <Button variant="secondary" onClick={() => setEntries([...entries, { spool: '', grams: '' }])}>{t('archive.add_spool')}</Button>}
          </>}
          {(!queue || !reason) && later.map(row => <div key={row.spool_id} className="flex items-center gap-3 min-h-11">
            <CheckTarget touch>
            <input className="h-6 w-6" aria-label={t('archive.deduct_anyway_from_spool_spool_id', { spool_id: row.spool_id })} type="checkbox" checked={overrides.includes(row.spool_id)} onChange={e => { setOverrides(e.target.checked ? [...overrides, row.spool_id] : overrides.filter(id => id !== row.spool_id)); if (e.target.checked) setReason('') }} /></CheckTarget>
            <span>{row.how === 'unknown_print_time' ? t('archive.the_print_time_is_unknown_so', { spool_id: row.spool_id })
              : row.how === 'unknown_balance_time' ? t('archive.the_balance_time_cannot_be_read', { spool_id: row.spool_id })
              : row.how === 'added' ? t('archive.spool_spool_id_this_spool_was', { spool_id: row.spool_id, time: formatDate(row.at, formatLocale) })
              : row.how === 'edited' ? t('archive.spool_spool_id_its_balance_was', { spool_id: row.spool_id })
              : row.how === 'weighed' ? t('archive.spool_spool_id_was_weighed_on', { spool_id: row.spool_id, time: formatDate(row.at, formatLocale) })
            : t('archive.spool_spool_id_was_how_on', { spool_id: row.spool_id, how: row.how, time: formatDate(row.at, formatLocale) })} {t('archive.deduct_anyway')}</span>
          </div>)}
        </>}
        <ManualReview data={data} reviewed={reviewed} onChange={(id, value) => setReviewed({ ...reviewed, [id]: value })} />
        <label className="block">{t('failure.note')}<input className={inputClass} maxLength={200} value={note} onChange={e => setNote(e.target.value)} /></label>
      </>}
    </>}
    {data?.settleable && validation && <p role="status">{validation}</p>}
    {data && result.isFetching && <p role="status">{t('archive.refreshing_filament_details')}</p>}
    {error && <p role="alert">{error}</p>}
    {uncertain && 'onSaved' in props && <Button onClick={async () => { try { props.onSaved(await archives.get(id)) } catch { setError(t('archive.the_updated_archive_could_not_be')) } }}>{t('archive.reload_this_print')}</Button>}
    {uncertain && queue && <Button onClick={() => window.location.reload()}>{t('archive.reload_this_print')}</Button>}
    <div className="flex flex-wrap gap-2"><Button className="min-h-11" variant="secondary" disabled={saving} onClick={onCancel}>{queue ? t('settle_queue.skip') : t('common.back')}</Button>
      {data?.settleable && <Button className="min-h-11" disabled={!initialized || saving || saved || uncertain || result.isFetching || result.isError || !!validation}
        onKeyDown={e => { if (e.repeat) e.preventDefault() }} onClick={save}>{saving ? t('common.saving') : data.prior_usage ? t('archive.keep_the_existing_deduction') : queue ? reason ? t('settle_queue.no_deduction') : t('settle_queue.settle') : t('archive.confirm_settlement')}</Button>}
    </div>
  </section>
}

function ManualReview({ data, reviewed, onChange }: { data: Pick<SettlementPreview, 'manual_usage'>; reviewed: Record<number, string>; onChange: (id: number, value: 'yes' | 'no') => void }) {
  const { t, formatLocale } = useTranslation()
  return <>{data.manual_usage.map(row => <fieldset key={row.usage_id} aria-describedby={`usage-${row.usage_id}`} className="min-w-0 rounded-md border border-[var(--brand-card-border)] p-2">
    <legend>{t('archive.was_this_for_this_print')}</legend>
    <p id={`usage-${row.usage_id}`}>{t('archive.value_g_from_spool_spool_id_3', { value: row.grams.toFixed(1), spool_id: row.spool_id, time: formatDate(row.used_at, formatLocale) })} {row.notes}</p>
    {(['yes', 'no'] as const).map(value => <span key={value} className="mr-4 inline-flex min-h-11 items-center gap-3"><CheckTarget touch><input className="h-6 w-6" aria-label={value === 'yes' ? t('common.yes') : t('common.no')} type="radio" name={`manual-${row.usage_id}`} checked={reviewed[row.usage_id] === value} onChange={() => onChange(row.usage_id, value)} /></CheckTarget> {value === 'yes' ? t('common.yes') : t('common.no')}</span>)}
  </fieldset>)}</>
}
