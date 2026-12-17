import { useTranslation } from '../../contexts/I18nContext'
import { useId, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { config } from '../../api'
import { farmInstants, farmWallMinute, zoneShortName } from '../../utils/farmTime'
import { parseServerDate } from '../../utils/shared'

const field = 'block min-h-[44px] min-w-0 w-full max-w-full rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-input-bg)] px-3 py-2 text-sm'

function FarmTimeField({ label, stored }: { label: string; stored?: string | null }) {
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

  return <div>
    <label htmlFor={inputId}>{label}{zone && ` (${zone})`}</label>
    <input id={inputId} type="datetime-local" required className={field} value={value}
      ref={el => { el?.setCustomValidity(error || (!zone ? t('jobTime.wait') : '')) }}
      onChange={e => { setEdited(e.target.value); setOccurrence('') }} />
    {error && <p role="alert">{error}</p>}
    {instants.length > 1 && <label>{t('jobTime.which_occurrence')}
      <select className={field} value={instants.find(i => i.slice(0, 16) === instant.slice(0, 16))}
        onChange={e => { setEdited(value); setOccurrence(e.target.value) }}>
        {instants.map(i => <option key={i} value={i}>{zoneShortName(zone!, new Date(i))}</option>)}
      </select>
    </label>}
    <input type="hidden" name="jobInstant" value={instant} />
  </div>
}

type Props = { notBefore?: string | null; due?: string | null; date: string; setDate: (date: string) => void; dueLabel: string }

export function JobStartFields({ notBefore, due, date, setDate, dueLabel }: Props) {
  const { t } = useTranslation()
  const dueId = useId()
  const [mode, setMode] = useState(notBefore ? 'after' : 'soon')
  return <fieldset className="min-w-0 space-y-2">
    <legend>{t('jobTime.start')}</legend>
    <label className="block"><span className="sr-only">{t('jobTime.start_preference')}</span>
      <select className={field} name="jobStart" value={mode} onChange={e => setMode(e.target.value)}>
        <option value="soon">{t('jobTime.as_soon_as_possible')}</option>
        <option value="after">{t('jobTime.not_before')}</option>
        <option value="finish">{t('jobTime.finish_by')}</option>
      </select>
    </label>
    {mode !== 'soon' && <FarmTimeField key={mode} label={mode === 'after' ? t('jobTime.not_before') : t('jobTime.finish_by')}
      stored={mode === 'after' ? notBefore : due} />}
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
