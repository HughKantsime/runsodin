import { jobStatusLabel } from '../jobs/jobUtils'
import { useTranslation } from '../../contexts/I18nContext'
import { useEffect, useState } from 'react'
import { orders, type OrderMeasuredCosts } from '../../api/orders'


export function MeasuredFilamentView({ value }: { value: OrderMeasuredCosts }) {
  const { t } = useTranslation()
  const reasons: Record<string, string> = {
    inventory_shortfall: t('measured.measured_consumption_exceeds_recorded_inventory'),
    missing_measurement: t('measured.printer_consumption_was_not_reported'),
    invalid_measurement: t('measured.printer_consumption_is_invalid'),
    missing_historical_valuation: t('measured.historical_valuation_evidence_is_unavailable'),
    unresolved_allocation: t('measured.measured_consumption_cannot_be_allocated'),
    unresolved_purchase_evidence: t('measured.frozen_purchase_evidence_is_incomplete'),
    currency_mismatch: t('measured.currencies_do_not_agree'),
    valuation_bound_exceeded: t('measured.valuation_exceeds_supported_bounds'),
    mixed_order_plate: t('measured.plate_consumption_belongs_to_multiple'),
    archive_ownership_unresolved: t('measured.historical_content_ownership_is_unresolved'),
    open_attempt: t('measured.attempt_is_still_open'),
    missing_terminal_observation: t('measured.terminal_measurement_has_not_been'),
    no_participating_attempts: t('measured.no_participating_physical_attempts_are'),
  }

  const money = (amount: string | null, currency: string | null) => amount !== null && currency
    ? new Intl.NumberFormat('en-US', { style: 'currency', currency, currencyDisplay: 'code' }).format(Number(amount)).replace(/\u00a0/g, ' ') : t('measured.unavailable')
  const total = money(value.measured_filament_known_subtotal, value.currency)
  return <>
    <p>{value.filament_state === 'fully_measured' ? t('measured.printer_reported_estimate', { total })
      : value.measured_filament_known_subtotal !== null ? t('measured.known_measured_filament_cost', { total }) : t('measured.measured_cost_unavailable')}</p>
    <p className="text-sm text-[var(--brand-text-secondary)]">{t('measured.estimate')}</p>
    {value.filament_state !== 'fully_measured' && <p className="text-sm">{t('measured.partial_coverage_known_unresolved_open', { known_attempts: value.known_attempts, unresolved_attempts: value.unresolved_attempts, open_attempts: value.open_attempts })}</p>}
    {value.successful_subtotal !== null && <p>{t('measured.successful_attempts', { value: money(value.successful_subtotal, value.currency) })}</p>}
    {value.failed_cancelled_subtotal !== null && <p>{t('measured.failed_cancelled_attempts', { value: money(value.failed_cancelled_subtotal, value.currency) })}</p>}
    {value.reasons.length > 0 && <ul className="text-sm list-disc pl-5">{value.reasons.map(reason => <li key={reason}>{reasons[reason] || t('measured.evidence_unavailable')}</li>)}</ul>}
    {value.attempts.length > 0 && <details><summary className="cursor-pointer">{t('measured.attempt_breakdown')}</summary>
      <ul className="space-y-2 mt-2 text-sm">{value.attempts.map((attempt, index) => <li key={attempt.attempt_id ?? `unresolved-${index}`}>
        {attempt.attempt_id === null ? t('measured.unresolved_attempt') : t('measured.attempt', { attempt_id: attempt.attempt_id })}: {jobStatusLabel(attempt.outcome, t)} — {attempt.measurement_basis === 'printer_reported' ? t('measured.basis') : t('measured.measurement_unavailable')}; {money(attempt.amount, attempt.currency)}
        {attempt.reason && <span> — {reasons[attempt.reason] || t('measured.evidence_unavailable')}</span>}
      </li>)}</ul>
    </details>}
    <p className="text-sm text-[var(--brand-text-secondary)]">{t('measured.filament_only_production_cogs_and')}</p>
  </>
}

export default function MeasuredFilamentCost({ orderId }: { orderId: number }) {
  const { t } = useTranslation()
  const [result, setResult] = useState<{ orderId: number; value?: OrderMeasuredCosts; failed?: boolean } | null>(null)
  useEffect(() => {
    let active = true
    setResult(null)
    orders.measuredCosts(orderId).then(value => { if (active) setResult({ orderId, value }) })
      .catch(() => { if (active) setResult({ orderId, failed: true }) })
    return () => { active = false }
  }, [orderId])
  const current = result?.orderId === orderId ? result : null
  return <section aria-label={t('measured.measured_filament_cost')} className="rounded-md border border-[var(--brand-card-border)] p-4 space-y-2">
    <h3 className="font-medium">{t('measured.measured_filament_cost')}</h3>
    {!current ? <p role="status">{t('measured.loading_measured_costs')}</p> : current.value ? <MeasuredFilamentView value={current.value} />
      : <p>{t('measured.denied')}</p>}
  </section>
}
