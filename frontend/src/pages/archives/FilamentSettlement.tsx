import { useTranslation } from '../../contexts/I18nContext'
import { useEffect, useRef, useState } from 'react'
import { archives } from '../../api'
import type { Archive } from '../../types'
import { canDo } from '../../permissions'
import { Button, Modal } from '../../components/ui'
import { formatDate } from '../../utils/shared'
import FilamentCorrection from './FilamentCorrection'
import SettlementForm, { deductionOptions } from './SettlementForm'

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
    {shown.accounting_state === 'accounted' && canDo('archives.correct_filament') &&
      <FilamentCorrection key={archive.id} id={archive.id} onRefresh={setUpdated} />}
    {needsAttention && <div ref={attentionStatus} tabIndex={-1} className="mb-4 rounded-md border border-amber-500/40 p-3 text-sm" role="status">
      <p>{shown.accounting_cause?.title || t('archive.this_print_needs_its_filament_settled')}</p>
      <p>{shown.accounting_cause?.next_step || t('archive.settle_this_print')}</p>
      {shown.consumption?.filter(item => item.slot_number != null).map((item, i) => <p key={i}>{t('archive.slot_slot_number_value', { slot_number: item.slot_number, value: item.grams_used != null ? `${item.grams_used.toFixed(1)} g` : t('jobs.quantity') })}{item.measured_grams !== undefined && ` ${item.measured_grams === null ? t('archive.from_sliced_no_ams') : t('archive.from_sliced_ams_value', { value: item.measured_grams.toFixed(1) })}`}</p>)}
      {reloadRequired && <><p>{t('archive.reload_this_print_before_trying_again')}</p><Button onClick={async () => { try { setUpdated(await archives.get(archive.id)); setReloadRequired(false) } catch { /* Keep the reload requirement until a fresh read succeeds. */ } }}>{t('archive.reload_this_print')}</Button></>}
      {needsSettlement && !reloadRequired && canDo('archives.settle_filament') && <Button className="mt-2" onClick={() => setEditing(true)}>{t('archive.settle_filament')}</Button>}
    </div>}
  </>
}
