import { useTranslation } from '../../contexts/I18nContext'
import { useId, useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { config, jobs } from '../../api'
import { useLicense } from '../../LicenseContext'
import { useMoney } from '../../contexts/DisplayCurrency'
import Button from '../ui/Button'
import { farmInstants, farmWallMinute, zoneShortName } from '../../utils/farmTime'
import { parseServerDate } from '../../utils/shared'

const field = 'block min-h-[44px] min-w-0 w-full max-w-full rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-input-bg)] px-3 py-2 text-sm'

function FarmTimeField({ label, stored, onFinishChange }: {
  label: string; stored?: string | null; onFinishChange?: (changed: boolean) => void
}) {
  const { t } = useTranslation()
  const inputId = useId()
  const { data, isError } = useQuery({ queryKey: ['config'], queryFn: () => config.get(), staleTime: 30000 })
  const zone = data?.farm_timezone_effective?.zone
  const [edited, setEdited] = useState<string | null>(null)
  const [occurrence, setOccurrence] = useState('')
  const original = stored ? parseServerDate(stored) : null
  const value = edited ?? (original && zone ? farmWallMinute(original, zone) : '')
  const instants = value && zone ? farmInstants(value, zone) : []
  const instant = edited === null && original && zone ? original.toISOString() : occurrence || instants[0] || ''
  const error = isError ? t('jobTime.load_failed') :
    value && zone && !instants.length ? t('jobTime.invalid') : ''

  function edit(minute: string, selected = '') {
    setEdited(minute)
    setOccurrence(selected)
    if (onFinishChange) {
      const next = selected || (minute && zone && farmInstants(minute, zone)[0])
      onFinishChange(next !== (original?.toISOString() ?? ''))
    }
  }

  return <div>
    <label htmlFor={inputId}>{label}{zone && ` (${zone})`}</label>
    <input id={inputId} type="datetime-local" required className={field} value={value}
      ref={el => { el?.setCustomValidity(error || (!zone ? t('jobTime.wait') : '')) }}
      onChange={e => edit(e.target.value)} />
    {error && <p role="alert">{error}</p>}
    {instants.length > 1 && <label>{t('jobTime.which_occurrence')}
      <select className={field} value={instants.find(i => i.slice(0, 16) === instant.slice(0, 16))}
        onChange={e => edit(value, e.target.value)}>
        {instants.map(i => <option key={i} value={i}>{zoneShortName(zone!, new Date(i))}</option>)}
      </select>
    </label>}
    <input type="hidden" name="jobInstant" value={instant} />
  </div>
}

function CheapestStart({ jobId, changed, onUse }: { jobId: number; changed: boolean; onUse: (instant: string) => void }) {
  const { t, locale } = useTranslation()
  const money = useMoney()
  const request = useMutation({ mutationFn: () => jobs.cheapestStart(jobId) })
  const result = request.data
  const start = result?.start
  const settings = useQuery({ queryKey: ['config'], queryFn: () => config.get(), staleTime: 30000, enabled: !!start })
  const zone = settings.data?.farm_timezone_effective?.zone
  const time = start && zone && new Date(start).toLocaleString(locale, {
    timeZone: zone, weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZoneName: 'short',
  })
  const rate = (value: number | null) => money(value, t('common.unknown'), 'rate')
  const reasons = {
    no_tariff: t('jobTime.no_tariff'),
    duration_unknown: t('jobTime.duration_unknown'),
    now_is_cheapest: t('jobTime.now_is_cheapest'),
    no_slack: t('jobTime.no_slack'),
    too_long: t('jobTime.too_long'),
    not_editable: t('jobTime.not_editable'),
    not_waiting: t('jobTime.not_waiting'),
  }
  return <div className="min-w-0 space-y-2 break-words text-sm">
    <Button type="button" variant="secondary" className="min-h-11 max-w-full" loading={request.isPending} disabled={changed}
      onClick={() => request.mutate()}>{t('jobTime.find_cheapest')}</Button>
    {changed && <p role="status">{t('jobTime.save_first')}</p>}
    {request.isError && <p role="alert">{request.error.message || t('jobTime.search_failed')}</p>}
    {start && !zone && !settings.isPending && <p role="alert">{t('jobTime.load_failed')}</p>}
    <div role="status" className="space-y-1">
      {result?.reason && <p>{reasons[result.reason]}</p>}
      {result && time && <>
        <p>{t('jobTime.cheapest', { time, price: rate(result.price_at_start), now: rate(result.price_now) })}</p>
        {result.saving != null && result.saving >= .01 && <p>{t('jobTime.saving', { saving: money(result.saving) })}</p>}
        <p className="text-[var(--brand-text-muted)]">{t('jobTime.earliest')}</p>
      </>}
    </div>
    {start && time && <Button type="button" variant="secondary" className="min-h-11 max-w-full"
      onClick={() => onUse(start)}>{t('jobTime.use_time')}</Button>}
  </div>
}

type Props = { jobId?: number; printChanged?: boolean; notBefore?: string | null; due?: string | null; date: string; setDate: (date: string) => void; dueLabel: string }

export function JobStartFields({ jobId, printChanged, notBefore, due, date, setDate, dueLabel }: Props) {
  const { t } = useTranslation()
  const licensed = useLicense().hasFeature('auto_planning')
  const dueId = useId()
  const [mode, setMode] = useState(notBefore ? 'after' : 'soon')
  const [applied, setApplied] = useState({ instant: notBefore, revision: 0 })
  const [finishChanged, setFinishChanged] = useState(false)
  const changed = printChanged || (date || '') !== (due?.split('T')[0] ?? '') || finishChanged
  return <fieldset className="min-w-0 space-y-2">
    <legend>{t('jobTime.start')}</legend>
    <label className="block"><span className="sr-only">{t('jobTime.start_preference')}</span>
      <select className={field} name="jobStart" value={mode} onChange={e => { setMode(e.target.value); setFinishChanged(false) }}>
        <option value="soon">{t('jobTime.as_soon_as_possible')}</option>
        <option value="after">{t('jobTime.not_before')}</option>
        <option value="finish">{t('jobTime.finish_by')}</option>
      </select>
    </label>
    {mode !== 'soon' && <FarmTimeField key={mode + applied.revision} label={mode === 'after' ? t('jobTime.not_before') : t('jobTime.finish_by')}
      stored={mode === 'after' ? applied.instant : due} onFinishChange={mode === 'finish' && jobId != null ? setFinishChanged : undefined} />}
    {/* Remount on edits so even a pending search cannot restore an obsolete suggestion. */}
    {jobId != null && licensed && <CheapestStart key={changed ? 'edited' : 'saved'} jobId={jobId} changed={changed} onUse={instant => {
      setMode('after')
      setApplied(previous => ({ instant, revision: previous.revision + 1 }))
    }} />}
    {mode === 'finish' ? <label className="flex min-h-[44px] items-center gap-2">
      <input type="checkbox" name="holdStart" /> {t('jobTime.hold')}
    </label> : <div>
      <label htmlFor={dueId} className="block">{dueLabel}</label>
      <input id={dueId} type="date" name="jobDue" className={field} value={date || ''} onChange={e => setDate(e.target.value)} />
    </div>}
  </fieldset>
}

export function jobTimeValues(form: HTMLFormElement, original?: { due_date?: string | null; not_before?: string | null }) {
  const data = new FormData(form)
  const mode = data.get('jobStart')
  const instant = data.get('jobInstant')
  if (mode === 'finish') {
    return data.has('holdStart') ? { due_date: instant, hold_start_until_due: true } : { due_date: instant, not_before: null }
  }
  const date = data.get('jobDue')
  const previousDue = original?.due_date
  const due = date && previousDue?.split('T')[0] === date ? previousDue : date || null
  const start = mode === 'after' ? instant : null
  if (original) {
    const previousStart = original.not_before ? parseServerDate(original.not_before).toISOString() : null
    if (start === previousStart) return { due_date: due }
  }
  return { due_date: due, not_before: start }
}
