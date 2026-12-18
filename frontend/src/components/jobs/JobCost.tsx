import { useTranslation } from '../../contexts/I18nContext'
import { english } from '../../i18n/translate'
import { tariffQuery } from '../../api/energyTariff'
import { useMoney } from '../../contexts/DisplayCurrency'
import { formatMoney } from '../../utils/formatMoney'
import { createContext, useContext, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { pricingConfig } from '../../api'
import { jobCost, type CostUnknownReason, type JobCost as Cost } from '../../api/jobCost'

const FINISHED = ['completed', 'failed', 'cancelled']
const hours = (value: number) => `${Number(value.toFixed(2))} h`


// "Estimate $A, actual $B" in one line; a partial total is always "at least".
export function costSummary(cost: Cost, money = (value: number) => formatMoney(value, null), t = english): string {
  const estimate = cost.estimate != null ? t('jobCost.estimate', { value: money(cost.estimate) }) : t('jobCost.no_estimate')
  if (cost.state === 'none') return t('jobCost.none', { estimate })
  if (cost.state === 'partial') return t('jobCost.minimum', { estimate, other: money(cost.total ?? 0) })
  return t('jobCost.actual', { estimate, other: money(cost.total ?? 0) })
}

function difference(cost: Cost, money: (value: number) => string, t = english): string | null {
  if (cost.state !== 'complete' || cost.difference == null) return null
  if (cost.difference === 0) return t('jobCost.same_as_the_estimate')
  return cost.difference > 0 ? t('jobCost.more_than_the_estimate', { value: money(cost.difference) }) : t('jobCost.less_than_the_estimate', { value: money(-cost.difference) })
}

function Line({ label, value }: { label: string; value: string }) {
  return <li className="flex justify-between gap-3"><span className="min-w-0 break-words">{label}</span><span className="font-mono shrink-0">{value}</span></li>
}

function Breakdown({ cost }: { cost: Cost }) {
  const { t } = useTranslation()
  const money = useMoney()
  const SOURCE_TEXT: Record<string, string> = {
    measured: t('jobCost.printer_reading'),
    sliced_confirmed: t('jobCost.sliced_confirmed'),
    sliced_estimate: t('jobCost.from_the_sliced_file'),
  }
  const failed = (cost.attempts ?? []).filter(attempt => attempt.outcome === 'failed' || attempt.outcome === 'cancelled')
  const settings = cost.from_settings
  return <div className="mt-2 space-y-2 text-xs">
    <div>
      <div className="font-medium">{t('jobCost.filament_used_recorded')}</div>
      <ul className="space-y-0.5">
        {(cost.material?.spools ?? []).map((spool, index) => <Line key={`${spool.spool_id}-${index}`}
          label={`${spool.name || t('stock.spool')}${spool.spool_id != null ? t('jobCost.spool', { spool_id: spool.spool_id }) : ''}: ${Number(spool.grams.toFixed(1))} g${spool.provenance && SOURCE_TEXT[spool.provenance] ? `, ${SOURCE_TEXT[spool.provenance]}` : ''}`}
          value={spool.amount == null ? t('slot.unknown') : money(spool.amount)} />)}
        {(cost.material?.spools ?? []).length === 0 && <li>{t('jobCost.no_filament_use_on_record')}</li>}
      </ul>
    </div>
    {cost.machine && <div>
      <div className="font-medium">{t('jobCost.machine_time_recorded_hours', { value: cost.machine.electricity?.basis === 'time_of_day' ? t('jobCost.priced_by_time_of_day') : t('jobCost.at_current_rates') })}</div>
      <ul><Line label={`${hours(cost.machine.hours)}${cost.machine.rate_per_hour != null ? t('jobCost.at_per_hour', { value: money(cost.machine.rate_per_hour, t('common.unknown'), 'rate') }) : ''}`}
        value={cost.machine.complete ? money(cost.machine.amount) : cost.machine.amount > 0 ? t('jobCost.at_least', { value: money(cost.machine.amount) }) : t('slot.unknown')} /></ul>
    </div>}
    {settings && <div>
      <div className="font-medium">{t('jobCost.from_settings_not_measured_at')}</div>
      {settings.complete ? <ul className="space-y-0.5">
        <Line label={t('jobCost.labour')} value={money(settings.labor ?? 0)} />
        <Line label={t('jobCost.packaging')} value={money(settings.packaging ?? 0)} />
        <Line label={t('jobCost.other_costs')} value={money(settings.other ?? 0)} />
        <Line label={t('jobCost.overhead')} value={money(settings.overhead ?? 0)} />
      </ul> : <p>{t('slot.unknown')}</p>}
    </div>}
    {failed.length > 0 && <div>
      <div className="font-medium">{t('jobCost.failed_or_cancelled_attempts_already')}</div>
      <ul className="space-y-0.5">
        {failed.map(attempt => <Line key={attempt.id}
          label={`${attempt.outcome === 'failed' ? t('jobCost.failed_attempt') : t('jobCost.cancelled_attempt')}${attempt.hours != null ? `, ${hours(attempt.hours)}` : ''}`}
          value={attempt.complete ? money(attempt.amount) : t('jobCost.at_least', { value: money(attempt.amount) })} />)}
      </ul>
    </div>}
    <p className="text-[var(--brand-text-muted)]">{t('jobCost.allowance')}</p>
  </div>
}

// detail: the job detail card (summary first, breakdown on click). Otherwise the opened row panel.
function CostBody({ jobId, detail }: { jobId: number; detail: boolean }) {
  const { t } = useTranslation()
  const money = useMoney()
  const [open, setOpen] = useState(!detail)
  const query = useQuery({ queryKey: ['job-cost', jobId], queryFn: () => jobCost.get(jobId), retry: false, staleTime: 60000 })
  if (query.isLoading) return detail ? null : <p role="status" className="text-xs">{t('jobCost.loading_cost')}</p>
  if (query.isError) return detail ? null : <p role="status" className="text-xs">{t('jobCost.cost_unavailable')}</p>
  const cost = query.data
  if (!cost || !cost.finished) return null
  const energy = cost.energy
  const sources = { measured: t('jobCost.measured'), nominal: t('jobCost.from_nominal_wattage'), mixed: t('jobCost.measured_and_from_nominal_wattage') }
  const carbon = energy && energy.carbon_g != null && <p>{t('jobCost.carbon', { value: energy.complete ? Math.round(energy.carbon_g) : t('jobCost.at_least', { value: Math.round(energy.carbon_g) }), kwh: energy.kwh, detail: sources[energy.source] })}</p>
  if (!cost.configured && !carbon) return null
  const UNKNOWN_TEXT: Record<CostUnknownReason, string> = {
    usage_not_recorded: t('jobCost.usage_missing'),
    usage_unmeasured: t('jobCost.estimated'),
    spool_price_missing: t('jobCost.no_price'),
    spool_weight_missing: t('jobCost.no_weight'),
    price_not_recorded: t('jobCost.price_missing'),
    print_time_not_recorded: t('jobCost.no_time'),
    attempt_not_finished: t('jobCost.a_print_attempt_has_no'),
    settings_incomplete: t('jobCost.pricing_settings_are_incomplete'),
  }
  const reasons = [...new Set((cost.unknown ?? []).map(item => UNKNOWN_TEXT[item.reason] ?? t('jobCost.a_cost_was_not_recorded')))]
  const delta = difference(cost, money, t)
  return <section aria-label={t('jobCost.print_cost')} className={detail ? 'bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4 text-sm break-words' : 'text-sm break-words'}>
    {detail && <h4 className="text-[var(--brand-text-secondary)] text-xs uppercase tracking-wide mb-2">{t('models.cost')}</h4>}
    {cost.configured && <p>{costSummary(cost, money, t)}</p>}
    {carbon}
    {delta && <p className="text-xs text-[var(--brand-text-muted)]">{delta}</p>}
    {cost.state === 'partial' && <div className="text-xs text-[var(--brand-text-muted)]">
      <p>{t('jobCost.not_the_full_cost_unknown')}</p>
      <ul className="list-disc pl-4">{reasons.map(reason => <li key={reason}>{reason}</li>)}</ul>
    </div>}
    {cost.configured && cost.state !== 'none' && <>
      {detail && <button type="button" aria-expanded={open} onClick={() => setOpen(value => !value)}
        className="block min-h-[24px] text-xs underline text-[var(--brand-text-muted)]">{open ? t('jobCost.hide_breakdown') : t('jobCost.show_breakdown')}</button>}
      {open && <Breakdown cost={cost} />}
    </>}
  </section>
}

// Whether pricing settings have been saved, read once by the page that lists jobs (Jobs.tsx) so
// that rows do not each ask for it. Costs stay hidden until this is true.
export const PricingConfigured = createContext(false)

// What a finished job cost to print, next to its estimate. Hidden until pricing has been saved
// (the same `configured` rule as the Models page) and for jobs that have not finished.
// compact: a list row shows a "Cost" toggle and loads the figures only when it is opened.
export default function JobCost({ jobId, status, compact = false }: { jobId: number; status: string; compact?: boolean }) {
  if (!jobId || !FINISHED.includes(status)) return null
  return compact ? <RowCost jobId={jobId} /> : <DetailCost jobId={jobId} />
}

function DetailCost({ jobId }: { jobId: number }) {
  const { data: settings } = useQuery({ queryKey: ['pricing-config'], queryFn: () => pricingConfig.get(), staleTime: 60000 })
  const configured = (settings as { configured?: boolean } | undefined)?.configured
  const { data: tariff } = useQuery({ ...tariffQuery, enabled: configured === false })
  if (!configured && !(configured === false && tariff?.has_carbon_history)) return null
  return <CostBody jobId={jobId} detail />
}

function RowCost({ jobId }: { jobId: number }) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  if (!useContext(PricingConfigured)) return null
  return <div>
    <button type="button" aria-expanded={open} onClick={() => setOpen(value => !value)}
      className="block min-h-[24px] text-xs underline text-[var(--brand-text-muted)]">{open ? t('jobCost.hide_cost') : t('models.cost')}</button>
    {open && <CostBody jobId={jobId} detail={false} />}
  </div>
}
