import { useTranslation } from '../../contexts/I18nContext'
import { causeText } from '../../i18n/accountingCause'
import { useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { archives } from '../../api'
import type { Archive } from '../../types'
import { canDo } from '../../permissions'
import { Button, Modal } from '../../components/ui'
import { formatDate } from '../../utils/shared'
import FilamentCorrection from './FilamentCorrection'
import FilamentShortfall from './FilamentShortfall'
import MoveFilamentShortfall from './MoveFilamentShortfall'
import SettlementForm, { deductionOptions } from './SettlementForm'

export default function FilamentAccounting({ archive }: { archive: Archive }) {
  const { t, formatLocale } = useTranslation()
  const queryClient = useQueryClient()
  const [editing, setEditing] = useState<'settle' | 'shortfall' | 'move' | null>(null)
  const [busy, setBusy] = useState(false)
  const [reloadRequired, setReloadRequired] = useState(false)
  const [updated, setUpdated] = useState<Archive | null>(null)
  const shown = updated || archive
  const cause = causeText(t, shown.accounting_cause)
  const settledStatus = useRef<HTMLDivElement>(null)
  const attentionStatus = useRef<HTMLDivElement>(null)
  const needsAttention = shown.accounting_state === 'unresolved' || shown.accounting_state === 'reconciliation_required'
  useEffect(() => {
    if (editing) return
    if (reloadRequired || (updated && needsAttention)) attentionStatus.current?.focus()
    else if (updated?.accounting_settled) settledStatus.current?.focus()
  }, [editing, reloadRequired, updated, needsAttention])
  // The filtered list owns the detail panel. Refresh on dismissal so the settled line stays visible.
  // A stored move can leave another shortfall, even if re-reading the print fails.
  const [shortfallStored, setShortfallStored] = useState(false)
  const refreshReview = shortfallStored || updated?.accounting_reason === 'operator_accepted_shortfall'
  useEffect(() => {
    if (refreshReview) return () => { void queryClient.invalidateQueries({ queryKey: ['archives'] }) }
  }, [queryClient, refreshReview])
  const needsSettlement = shown.accounting_state === 'unresolved' && shown.settleable === true
  const maySettle = canDo('archives.settle_filament') && !reloadRequired
  const canCloseShortfall = maySettle && shown.accounting_state === 'reconciliation_required' && shown.shortfall_closable === true
  const canMove = maySettle && shown.shortfall_movable === true
  const saved = (value: Archive) => { setUpdated(value); setReloadRequired(false); setEditing(null) }
  const shortfallProps = {
    archive: shown,
    onSaved: saved,
    onClose: (reload: boolean) => { setReloadRequired(reload); setEditing(null) },
    onCommitted: () => {
      setShortfallStored(true)
      if (editing !== 'move') return
      void queryClient.invalidateQueries({ queryKey: ['settlement-spools'], refetchType: 'none' })
      for (const key of ['filament-correction', 'spools', 'spool-history', 'job-cost', 'archive-compare']) {
        void queryClient.invalidateQueries({ queryKey: [key] })
      }
    },
  }

  function consumptionLine(item: NonNullable<Archive['consumption']>[number], i: number) {
    const description = item.spool_id != null && item.grams_used != null
      ? item.deducted_now_g != null && item.shortfall_moved_to == null && shown.accounting_reason !== 'operator_accepted_shortfall'
        ? t('archive.value_g_from_spool_spool_id', { value: item.grams_used.toFixed(1), spool_id: item.spool_id, number: item.deducted_now_g.toFixed(1) })
        : t('archive.value_g_from_spool_spool_id_2', { value: item.grams_used.toFixed(1), spool_id: item.spool_id })
      : item.reason === 'usage_listed_on_another_archive' ? t('archive.the_existing_deduction_is_listed_on') : item.reason === 'accept_existing' ? t('archive.no_further_deduction_existing_deduction_kept') : deductionOptions(t).find(([value]) => value === item.reason)?.[1] ?? item.reason ?? t('archive.no_further_deduction')
    return <p key={i}>{description}{item.remaining_unknown ? t('archive.unknown_balance') : ''}
      {item.balance_kept && <span className="block">{t('archive.move_shortfall_balance_kept')}</span>}
    </p>
  }

  return <>
    {editing === 'settle' && <Modal isOpen onClose={() => { if (!busy) setEditing(null) }} title={t('archive.settle_filament')}><SettlementForm id={archive.id} onBusy={setBusy} onCancel={() => setEditing(null)} onRefresh={value => { if (value) setUpdated(value); setReloadRequired(value === null) }} onSaved={saved} /></Modal>}
    {editing === 'shortfall' && <FilamentShortfall {...shortfallProps} />}
    {editing === 'move' && <MoveFilamentShortfall {...shortfallProps} />}
    {!needsAttention && shown.accounting_settled && <div ref={settledStatus} tabIndex={-1} className="mb-4 text-sm" role="status">
      <p>{shown.accounting_settled.by ? t('archive.filament_settled_by_by_on_time', { by: shown.accounting_settled.by, time: formatDate(shown.accounting_settled.at, formatLocale) }) : t('archive.filament_settled_on_time', { time: formatDate(shown.accounting_settled.at, formatLocale) })}</p>
      {shown.consumption?.map(consumptionLine)}
    </div>}
    {shown.accounting_state === 'accounted' && canDo('archives.correct_filament') &&
      <FilamentCorrection key={archive.id} id={archive.id} onRefresh={setUpdated} />}
    {(needsAttention || reloadRequired || canMove) && <div ref={attentionStatus} tabIndex={-1} className="mb-4 rounded-md border border-amber-500/40 p-3 text-sm" role="status">
      {needsAttention && <>
        <p>{cause.title || t('archive.this_print_needs_its_filament_settled')}</p>
        <p>{cause.next || t('archive.settle_this_print')}</p>
        {shown.consumption?.filter(item => item.balance_kept).map(consumptionLine)}
        {shown.consumption?.filter(item => item.slot_number != null).map((item, i) => <p key={i}>{t('archive.slot_slot_number_value', { slot_number: item.slot_number, value: item.grams_used != null ? `${item.grams_used.toFixed(1)} g` : t('jobs.quantity') })}{item.measured_grams !== undefined && ` ${item.measured_grams === null ? t('archive.from_sliced_no_ams') : t('archive.from_sliced_ams_value', { value: item.measured_grams.toFixed(1) })}`}</p>)}
      </>}
      {reloadRequired && <><p>{t('archive.reload_this_print_before_trying_again')}</p><Button onClick={async () => { try { setUpdated(await archives.get(archive.id)); setReloadRequired(false) } catch { /* Keep the reload requirement until a fresh read succeeds. */ } }}>{t('archive.reload_this_print')}</Button></>}
      {needsSettlement && maySettle && <Button className="mt-2" onClick={() => setEditing('settle')}>{t('archive.settle_filament')}</Button>}
      {(canCloseShortfall || canMove) && <div className="mt-2 flex flex-wrap gap-2">
        {canCloseShortfall && <Button className="min-h-11" onClick={() => setEditing('shortfall')}>{t('archive.keep_as_recorded')}</Button>}
        {canMove && <Button className="min-h-11 max-w-full whitespace-normal break-words" onClick={() => setEditing('move')}>{t('archive.another_roll_took_over')}</Button>}
      </div>}
    </div>}
  </>
}
