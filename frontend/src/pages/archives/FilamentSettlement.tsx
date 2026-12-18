import { requestMessage } from '../../i18n/requestError'
import type { Translate } from '../../i18n/translate'
import { useTranslation } from '../../contexts/I18nContext'
import { useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { archives, spools } from '../../api'
import type { Archive, NoDeduction, SettlementPreview } from '../../types'
import { canDo } from '../../permissions'
import { Button, Modal } from '../../components/ui'
import CheckTarget from '../../components/ui/CheckTarget'
import { formatDate } from '../../utils/shared'

function deductionOptions(t: Translate): [NoDeduction, string][] {
  return [
    ['nothing_extruded', t('archive.no_further_deduction_nothing_was_extruded')],
    ['recorded_by_hand', t('archive.no_further_deduction_recorded_by_hand')],
    ['spool_not_tracked', t('archive.no_further_deduction_spool_is_not')],
    ['balance_already_updated', t('archive.no_further_deduction_balance_already_updated')],
  ]
}
const inputClass = 'min-h-11 w-full rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-input-bg)] p-2'

export default function FilamentAccounting({ archive }: { archive: Archive }) {
  const { t, formatLocale } = useTranslation()
  const [editing, setEditing] = useState(false)
  const [busy, setBusy] = useState(false)
  const [reloadRequired, setReloadRequired] = useState(false)
  const [updated, setUpdated] = useState<Archive | null>(null)
  const shown = updated || archive
  const settledStatus = useRef<HTMLDivElement>(null)
  const attentionStatus = useRef<HTMLDivElement>(null)
  useEffect(() => { if (!editing && reloadRequired) attentionStatus.current?.focus() }, [editing, reloadRequired])
  useEffect(() => { if (!editing && updated?.accounting_settled) settledStatus.current?.focus() }, [editing, updated])
  const needsSettlement = shown.accounting_state === 'unresolved' && shown.settleable === true
  const needsAttention = shown.accounting_state === 'unresolved' || shown.accounting_state === 'reconciliation_required'
  return <>
    {editing && <Modal isOpen onClose={() => { if (!busy) setEditing(false) }} title={t('archive.settle_filament')}><SettlementForm id={archive.id} onBusy={setBusy} onCancel={() => setEditing(false)} onRefresh={value => { if (value) setUpdated(value); setReloadRequired(value === null) }} onSaved={value => { setUpdated(value); setReloadRequired(false); setEditing(false) }} /></Modal>}
    {shown.accounting_settled && <div ref={settledStatus} tabIndex={-1} className="mb-4 text-sm" role="status">
      <p>{shown.accounting_settled.by ? t('archive.filament_settled_by_by_on_time', { by: shown.accounting_settled.by, time: formatDate(shown.accounting_settled.at, formatLocale) }) : t('archive.filament_settled_on_time', { time: formatDate(shown.accounting_settled.at, formatLocale) })}</p>
      {shown.consumption?.map((item, i) => <p key={i}>{item.spool_id != null && item.grams_used != null
        ? item.deducted_now_g != null
          ? t('archive.value_g_from_spool_spool_id', { value: item.grams_used.toFixed(1), spool_id: item.spool_id, number: item.deducted_now_g.toFixed(1) })
          : t('archive.value_g_from_spool_spool_id_2', { value: item.grams_used.toFixed(1), spool_id: item.spool_id })
        : item.reason === 'usage_listed_on_another_archive' ? t('archive.the_existing_deduction_is_listed_on') : item.reason === 'accept_existing' ? t('archive.no_further_deduction_existing_deduction_kept') : deductionOptions(t).find(([value]) => value === item.reason)?.[1] ?? item.reason ?? t('archive.no_further_deduction')}{item.remaining_unknown ? t('archive.unknown_balance') : ''}</p>)}
    </div>}
    {needsAttention && <div ref={attentionStatus} tabIndex={-1} className="mb-4 rounded-md border border-amber-500/40 p-3 text-sm" role="status">
      <p>{shown.accounting_cause?.title || t('archive.this_print_needs_its_filament_settled')}</p>
      <p>{shown.accounting_cause?.next_step || t('archive.settle_this_print')}</p>
      {shown.consumption?.filter(item => item.slot_number != null).map((item, i) => <p key={i}>{t('archive.slot_slot_number_value', { slot_number: item.slot_number, value: item.grams_used != null ? `${item.grams_used.toFixed(1)} g` : t('jobs.quantity') })}{item.measured_grams !== undefined && ` ${item.measured_grams === null ? t('archive.from_sliced_no_ams') : t('archive.from_sliced_ams_value', { value: item.measured_grams.toFixed(1) })}`}</p>)}
      {reloadRequired && <><p>{t('archive.reload_this_print_before_trying_again')}</p><Button onClick={async () => { try { setUpdated(await archives.get(archive.id)); setReloadRequired(false) } catch { /* Keep the reload requirement until a fresh read succeeds. */ } }}>{t('archive.reload_this_print')}</Button></>}
      {needsSettlement && !reloadRequired && canDo('archives.settle_filament') && <Button className="mt-2" onClick={() => setEditing(true)}>{t('archive.settle_filament')}</Button>}
    </div>}
  </>
}

function SettlementForm({ id, onCancel, onSaved, onRefresh, onBusy }: { onBusy: (busy: boolean) => void; id: number; onCancel: () => void; onRefresh: (archive: Archive | null) => void; onSaved: (archive: Archive) => void }) {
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
  useEffect(() => { onBusy(saving) }, [saving, onBusy])
  const [saved, setSaved] = useState(false)
  const [uncertain, setUncertain] = useState(false)
  const selectedIds = entries.map(e => Number(e.spool)).filter(Boolean)
  const result = useQuery({ queryKey: ['filament-settlement', id, selectedIds], queryFn: () => archives.settlementPreview(id, selectedIds), retry: false, placeholderData: previous => previous })
  const options = useQuery({ queryKey: ['settlement-spools'], queryFn: () => spools.list(), retry: false })
  const data = result.data
  useEffect(() => {
    if (!data || initialized) return
    const grouped = new Map<number, { spool: string; grams: number | null }>()
    for (const item of data.suggested) {
      const previous = grouped.get(item.spool_id)
      grouped.set(item.spool_id, { spool: String(item.spool_id), grams: item.grams == null ? (previous?.grams ?? null) : (previous?.grams ?? 0) + item.grams })
    }
    const grams = data.grams.measured ?? data.grams.sliced_estimate
    setEntries(grouped.size ? [...grouped.values()].map(row => ({ spool: row.spool, grams: row.grams == null ? '' : row.grams.toFixed(1) })) : [{ spool: '', grams: grams == null ? '' : grams.toFixed(1) }])
    setReason(data.prior_usage ? 'accept_existing' : grouped.size > 0 && [...grouped.keys()].every(id => data.balance_set_after_print.some(row => row.spool_id === id && !row.how.startsWith('unknown_'))) ? 'balance_already_updated' : '')
    setInitialized(true)
  }, [data, initialized])
  const later = data?.balance_set_after_print.filter(row => selectedIds.includes(row.spool_id)) || []
  const gramsValue = (value: string) => Number(value.trim().replace(',', '.'))

  const save = async () => {
    if (!data) return
    setSaving(true); setError('')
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
      await queryClient.invalidateQueries({ queryKey: ['archives'] })
      await queryClient.invalidateQueries({ queryKey: ['archive-accounting-summary'] })
      onSaved(await archives.get(id))
    } catch (err) {
      if (committed) setError(t('archive.filament_was_settled_but_the_updated'))
      else {
        const network = !(err as { status?: number })?.status
        setUncertain(network)
        setError(network ? t('archive.odin_could_not_confirm_the_result') : err instanceof Error ? requestMessage(err, t) : t('archive.could_not_settle_filament_reload_this'))
        await result.refetch()
        try { onRefresh(await archives.get(id)) } catch { setUncertain(true); onRefresh(null) }
        await queryClient.invalidateQueries({ queryKey: ['archives'] })
        await queryClient.invalidateQueries({ queryKey: ['archive-accounting-summary'] })
      }
    } finally { setSaving(false) }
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
  if (saved) return <section className="mb-4 space-y-2" aria-label={t('archive.filament_settled')}><p role="status">{t('archive.filament_settled_2')}</p>{error && <p role="alert">{error}</p>}<Button onClick={async () => {
    try { onSaved(await archives.get(id)) } catch { setError(t('archive.the_updated_archive_could_not_be')) }
  }}>{t('archive.refresh_archive')}</Button></section>
  return <section aria-label={t('archive.settle_filament')} className="mb-4 space-y-3 rounded-md border border-amber-500/40 p-3 text-sm">

    {result.isLoading ? <p role="status">{t('archive.loading_filament_details')}</p> : result.isError ? <p role="alert">{t('archive.could_not_load_filament_details')} <button onClick={() => result.refetch()}>{t('common.retry')}</button></p> : data && <>
      <p>{data.cause.title}</p><p>{data.cause.next_step}</p>
      {!data.settleable ? <p>{data.not_settleable}</p> : <>
        {data.job_id == null && <p>{t('archive.manual_use_cannot_be_matched_to')}</p>}
        {data.prior_usage ? <p>{t('archive.keep_the_existing_deduction')}</p> : <>
          <label className="block">{t('archive.deduction')}<select className={inputClass} value={reason} onChange={e => setReason(e.target.value as NoDeduction | '')}>
            <option value="">{t('archive.deduct_filament')}</option>{deductionOptions(t).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select></label>
          {!reason && <>
            {options.isError && <p role="alert">{t('archive.could_not_load_spools')} <button onClick={() => options.refetch()}>{t('common.retry')}</button></p>}
            {entries.map((entry, index) => <div key={index} className="grid grid-cols-2 gap-2">
              <label>{t('archive.spool_number', { number: index + 1 })}<select className={inputClass} value={entry.spool} onChange={e => setEntries(entries.map((row, i) => i === index ? { ...row, spool: e.target.value } : row))}>
                <option value="">{t('spoolTag.choose')}</option>{(options.data || []).map(spool => <option key={spool.id} value={spool.id}>#{spool.id} {spool.filament_brand} {spool.filament_name}{spool.color_name ? ` · ${spool.color_name}` : ''}</option>)}
              </select></label>
              <label>{t('archive.grams_number', { number: index + 1 })}<input className={inputClass} type="text" inputMode="decimal" value={entry.grams} onChange={e => setEntries(entries.map((row, i) => i === index ? { ...row, grams: e.target.value } : row))} /></label>
              {entries.length > 1 && <Button variant="secondary" onClick={() => setEntries(entries.filter((_, i) => i !== index))}>{t('archive.remove_spool_number', { number: index + 1 })}</Button>}
            </div>)}
            {entries.length < 16 && <Button variant="secondary" onClick={() => setEntries([...entries, { spool: '', grams: '' }])}>{t('archive.add_spool')}</Button>}
          </>}
          {later.map(row => <div key={row.spool_id} className="flex items-center gap-3 min-h-11">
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
    {uncertain && <Button onClick={async () => { try { onSaved(await archives.get(id)) } catch { setError(t('archive.the_updated_archive_could_not_be')) } }}>{t('archive.reload_this_print')}</Button>}
    <div className="flex gap-2"><Button variant="secondary" disabled={saving} onClick={onCancel}>{t('common.back')}</Button>
      {data?.settleable && <Button disabled={!initialized || saving || uncertain || result.isFetching || result.isError || !!validation} onClick={save}>{saving ? t('common.saving') : data.prior_usage ? t('archive.keep_the_existing_deduction') : t('archive.confirm_settlement')}</Button>}
    </div>
  </section>
}

function ManualReview({ data, reviewed, onChange }: { data: SettlementPreview; reviewed: Record<number, string>; onChange: (id: number, value: 'yes' | 'no') => void }) {
  const { t, formatLocale } = useTranslation()
  return <>{data.manual_usage.map(row => <fieldset key={row.usage_id} aria-describedby={`usage-${row.usage_id}`} className="rounded-md border border-[var(--brand-card-border)] p-2">
    <legend>{t('archive.was_this_for_this_print')}</legend>
    <p id={`usage-${row.usage_id}`}>{t('archive.value_g_from_spool_spool_id_3', { value: row.grams.toFixed(1), spool_id: row.spool_id, time: formatDate(row.used_at, formatLocale) })} {row.notes}</p>
    {(['yes', 'no'] as const).map(value => <span key={value} className="mr-4 inline-flex min-h-11 items-center gap-3"><CheckTarget touch><input className="h-6 w-6" aria-label={value === 'yes' ? t('common.yes') : t('common.no')} type="radio" name={`manual-${row.usage_id}`} checked={reviewed[row.usage_id] === value} onChange={() => onChange(row.usage_id, value)} /></CheckTarget> {value === 'yes' ? t('common.yes') : t('common.no')}</span>)}
  </fieldset>)}</>
}
