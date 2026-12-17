import { useTranslation } from '../../contexts/I18nContext'
import { useEffect, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { CalendarClock, Plus, Trash2, Save, CheckCircle, Copy } from 'lucide-react'
import toast from 'react-hot-toast'
import { config as configApi } from '../../api'
import type { AppConfig, AttendedHoursConfig, AttendedHoursDay, AttendedHoursPatch } from '../../api/system'
import { getCurrentUser } from '../../permissions'
import { Button } from '../ui'
import { ATTENDED_DAYS, WEEKDAY_KEYS, normalizeAttendedHours } from '../../utils/attendedHours'
import { farmWindow } from '../../utils/farmTime'

const MAX_WINDOWS_PER_DAY = 4

function formatOneOffRange(start: string, end: string, zone: string, locale?: string) {
  const options: Intl.DateTimeFormatOptions = { weekday: 'short', month: 'short',
    day: 'numeric', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }
  let formatter: Intl.DateTimeFormat
  try {
    formatter = new Intl.DateTimeFormat(locale, { ...options, timeZone: zone })
  } catch {
    formatter = new Intl.DateTimeFormat(locale, { ...options, timeZone: 'UTC', timeZoneName: 'short' })
  }
  return `${formatter.format(new Date(start))} – ${formatter.format(new Date(end))}`
}

/** Settings > General card: "When someone is at the printers" (B135 Part A). */
export default function AttendedHoursSetting({ config }: { config?: AppConfig }) {
  const { t, formatLocale } = useTranslation()
  useEffect(() => {
    if (window.location.hash === '#settings-attended-hours') {
      document.getElementById('settings-attended-hours')?.scrollIntoView()
    }
  }, [])
  const weekday = new Intl.DateTimeFormat(t.locale, { weekday: 'long', timeZone: 'UTC' })
  // ATTENDED_DAYS starts on Monday, as did January 2024.
  const days = ATTENDED_DAYS.map(({ key }, index) => ({
    key, label: weekday.format(Date.UTC(2024, 0, 1 + index)),
  }))
  const queryClient = useQueryClient()
  const principal = getCurrentUser()
  const canEdit = principal?.role === 'admin' && principal?.group_id == null
  const stored = normalizeAttendedHours(config?.attended_hours)
  const [draft, setDraft] = useState<AttendedHoursPatch>({})
  const [clearMinutes, setClearMinutes] = useState<string | null>(null)
  const form = { ...stored, ...draft, weekly: { ...stored.weekly, ...draft.weekly } }
  const effectiveZone = config?.farm_timezone_effective?.zone
  const [saved, setSaved] = useState(false)
  const [error, setError] = useState('')
  const [visitStart, setVisitStart] = useState('')
  const [visitEnd, setVisitEnd] = useState('')
  const [awayStart, setAwayStart] = useState('')
  const [awayEnd, setAwayEnd] = useState('')

  const updateCache = (attended_hours: AttendedHoursConfig | undefined) => {
    if (attended_hours) queryClient.setQueryData<AppConfig>(['config'], old => ({ ...old, attended_hours }))
    for (const key of ['timeline', 'jobs']) queryClient.invalidateQueries({ queryKey: [key] })
    return queryClient.invalidateQueries({ queryKey: ['config'] })
  }

  const saveMutation = useMutation({
    mutationFn: (payload: AttendedHoursPatch) => configApi.update({ attended_hours: payload }),
    onSuccess: async response => {
      const refresh = updateCache(response.attended_hours)
      if (!response.attended_hours) await refresh
      setDraft({})
      setClearMinutes(null)
      setError('')
      setSaved(true)
      setTimeout(() => setSaved(false), 3000)
      toast.success(t('attendance.attended_hours_saved'))
    },
    onError: (err: any) => {
      const msg = err?.message || t('attendance.could_not_save_attended_hours')
      setError(msg)
      toast.error(msg)
    },
  })

  const setWeekly = (days: Partial<AttendedHoursConfig['weekly']>) =>
    setDraft(prev => ({ ...prev, weekly: { ...prev.weekly, ...days } }))
  const updateWindow = (day: AttendedHoursDay, index: number, endIdx: 0 | 1, value: string) => {
    const windows = form.weekly[day].map(([start, end], i): [string, string] =>
      i !== index ? [start, end] : endIdx === 0 ? [value, end] : [start, value])
    setWeekly({ [day]: windows })
  }

  const addWindow = (day: AttendedHoursDay) => {
    const existing = form.weekly[day]
    if (existing.length >= MAX_WINDOWS_PER_DAY) return
    const next: [string, string] = existing.length ? ['18:00', '20:00'] : ['09:00', '17:00']
    setWeekly({ [day]: [...existing, next] })
  }

  const removeWindow = (day: AttendedHoursDay, index: number) =>
    setWeekly({ [day]: form.weekly[day].filter((_, i) => i !== index) })

  const copyToWeekdays = () => {
    const source = WEEKDAY_KEYS.map(day => form.weekly[day]).find(windows => windows.length) || []
    const weekly: Partial<AttendedHoursConfig['weekly']> = {}
    for (const day of WEEKDAY_KEYS) {
      if (JSON.stringify(form.weekly[day]) !== JSON.stringify(source)) weekly[day] = source
    }
    setWeekly(weekly)
  }

  const exceptionMutation = useMutation({
    mutationFn: ({ kind, entry, remove }: { kind: 'visits' | 'away'; entry: { start: string; end: string }; remove: boolean }) =>
      remove ? configApi.removeException(kind, entry) : configApi.addException(kind, entry),
    onSuccess: (hours, { kind, remove }) => {
      updateCache(hours)
      setError('')
      if (!remove && kind === 'visits') { setVisitStart(''); setVisitEnd('') }
      if (!remove && kind === 'away') { setAwayStart(''); setAwayEnd('') }
    },
    onError: (err: Error) => setError(err.message),
  })
  const addOneOff = (kind: 'visits' | 'away') => {
    try {
      const entry = kind === 'visits' ? farmWindow(visitStart, visitEnd, effectiveZone, t)
        : farmWindow(awayStart, awayEnd, effectiveZone, t)
      exceptionMutation.mutate({ kind, entry, remove: false })
    } catch (err) {
      setError((err as Error).message)
    }
  }
  const removeOneOff = (kind: 'visits' | 'away', index: number) =>
    exceptionMutation.mutate({ kind, entry: stored[kind][index], remove: true })

  const handleSave = () => {
    for (const { key, label } of days) {
      for (const [s, e] of form.weekly[key]) {
        if (!s || !e || s >= e) {
          setError(t('attendance.label_end_time_must_be_after_start', { label }))
          return
        }
      }
    }
    const minutes = Number(clearMinutes ?? stored.bed_clear_minutes)
    if (clearMinutes === '' || !Number.isInteger(minutes) || minutes < 0 || minutes > 120) {
      setError(t('attendance.plate_clear_time_must_be_between_0'))
      return
    }
    setError('')
    saveMutation.mutate({ ...draft, ...(clearMinutes !== null && { bed_clear_minutes: minutes }) })
  }

  return (
    <fieldset
      disabled={!config || saveMutation.isPending || exceptionMutation.isPending}
      aria-labelledby="settings-attended-hours"
      className="min-w-0 bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4 md:p-6 mb-4 md:mb-6"
    >
      <div className="flex items-center gap-2 md:gap-3 mb-3">
        <CalendarClock size={18} className="text-[var(--brand-primary)]" />
        <h2 id="settings-attended-hours" className="text-lg md:text-xl font-display font-semibold scroll-mt-4">
          {t('attendance.when_someone_is_at_the_printers')}
        </h2>
      </div>
      <p className="text-sm text-[var(--brand-text-secondary)] mb-4">
        {t('attendance.tell_the_scheduler_when_a_person_is')}
      </p>

      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 mb-4">
        <label className="flex min-w-0 items-center gap-3 cursor-pointer">
          <button
            type="button"
            role="switch"
            aria-checked={form.enabled}
            aria-label={t('attendance.use_attended_hours_when_scheduling')}
            disabled={!canEdit}
            onClick={() => setDraft(prev => ({ ...prev, enabled: !form.enabled }))}
            className={`relative w-11 h-6 rounded-full transition-colors shrink-0 ${
              form.enabled ? 'bg-[var(--brand-primary)]' : 'bg-[var(--brand-input-bg)]'
            }`}
          >
            <div
              className={`absolute left-0 top-1/2 -translate-y-1/2 w-5 h-5 rounded-full bg-white shadow transition-transform ${
                form.enabled ? 'translate-x-[22px]' : 'translate-x-0.5'
              }`}
            />
          </button>
          <span className="min-w-0 whitespace-normal break-words text-sm">
            {form.enabled ? t('attendance.on_plan_around_attended_hours') : t('attendance.off_assume_someone_is_always_available')}
          </span>
        </label>

        <div className="flex items-center gap-2">
          <label htmlFor="attended-bed-clear-minutes" className="text-sm text-[var(--brand-text-secondary)] whitespace-nowrap max-sm:whitespace-normal">
            {t('attendance.plate_clear_time_min')}
          </label>
          <input
            id="attended-bed-clear-minutes"
            type="number"
            min={0}
            max={120}
            step={1}
            disabled={!canEdit}
            value={clearMinutes ?? stored.bed_clear_minutes}
            onChange={e => setClearMinutes(e.target.value)}
            className="w-20 bg-[var(--brand-input-bg)] text-[var(--brand-text-primary)] border border-[var(--brand-card-border)] rounded-md px-2 py-1.5 text-sm"
          />
        </div>
      </div>

      <p className="text-xs text-[var(--brand-text-muted)] mb-4">
        {t('attendance.weekly_hours_use_the_farm_time_zone', { zone: effectiveZone || '', limit: MAX_WINDOWS_PER_DAY })}
      </p>

      {/* Weekly grid */}
      <div className="mb-5">
        <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
          <h3 className="text-sm font-semibold text-[var(--brand-text-primary)]">{t('attendance.weekly_hours')}</h3>
          {canEdit && (
            <button
              type="button"
              onClick={copyToWeekdays}
              className="inline-flex items-center gap-1.5 text-xs px-2.5 py-1.5 rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-input-bg)] hover:border-[var(--brand-primary)] text-[var(--brand-text-secondary)]"
            >
              <Copy size={12} /> {t('attendance.copy_to_weekdays')}
            </button>
          )}
        </div>

        <div className="space-y-2">
          {days.map(({ key, label }) => {
            const windows = form.weekly[key]
            return (
              <div
                key={key}
                data-testid={`attended-day-${key}`}
                className="flex flex-col sm:flex-row sm:items-start gap-2 p-2.5 rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-content-bg)]/50"
              >
                <div className="w-24 shrink-0 text-sm font-medium pt-1">{label}</div>
                <div className="flex-1 flex flex-wrap items-center gap-2">
                  {windows.length === 0 && (
                    <span className="text-xs text-[var(--brand-text-muted)] py-1">{t('attendance.unattended_all_day')}</span>
                  )}
                  {windows.map(([start, end], idx) => (
                    <div key={`${key}-${idx}`} className="flex flex-wrap items-center gap-1.5 bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-2 py-1">
                      <input
                        type="time"
                        aria-label={t('attendance.label_window_index_start', { label, index: idx + 1 })}
                        disabled={!canEdit}
                        value={start}
                        onChange={e => updateWindow(key, idx, 0, e.target.value)}
                        className="bg-transparent text-sm text-[var(--brand-text-primary)]"
                      />
                      <span className="text-xs text-[var(--brand-text-muted)]">{t('service.to')}</span>
                      <input
                        type="time"
                        aria-label={t('attendance.label_window_index_end', { label, index: idx + 1 })}
                        disabled={!canEdit || end === '24:00'}
                        value={end === '24:00' ? '00:00' : end}
                        onChange={e => updateWindow(key, idx, 1, e.target.value)}
                        className="bg-transparent text-sm text-[var(--brand-text-primary)]"
                      />
                      <label className="text-xs">
                        <input type="checkbox" checked={end === '24:00'} disabled={!canEdit}
                          onChange={e => updateWindow(key, idx, 1, e.target.checked ? '24:00' : '23:59')} /> {t('attendance.until_midnight')}
                      </label>
                      {canEdit && (
                        <button
                          type="button"
                          aria-label={t('attendance.remove_label_window_index', { label, index: idx + 1 })}
                          onClick={() => removeWindow(key, idx)}
                          className="p-1 text-[var(--brand-text-muted)] hover:text-red-400"
                        >
                          <Trash2 size={14} />
                        </button>
                      )}
                    </div>
                  ))}
                  {canEdit && windows.length < MAX_WINDOWS_PER_DAY && (
                    <button
                      type="button"
                      onClick={() => addWindow(key)}
                      aria-label={t('attendance.add_window_for_label', { label })}
                      className="inline-flex items-center gap-1 text-xs px-2.5 py-1.5 rounded-md border border-dashed border-[var(--brand-card-border)] text-[var(--brand-text-secondary)] hover:border-[var(--brand-primary)]"
                    >
                      <Plus size={12} /> {t('attendance.add_window')}
                    </button>
                  )}
                </div>
              </div>
            )
          })}
        </div>
      </div>

      {/* One-off visits and absences */}
      <div className="grid grid-cols-1 md:grid-cols-2 gap-4 mb-4">
        <div className="rounded-md border border-[var(--brand-card-border)] p-3 bg-[var(--brand-content-bg)]/40">
          <h3 className="text-sm font-semibold mb-1">{t('attendance.one_off_visits')} {effectiveZone && `(${effectiveZone})`}</h3>
          <p className="text-xs text-[var(--brand-text-muted)] mb-2">
            {t('attendance.extra_times_someone_will_be_there_outside')}
          </p>
          {form.visits.length === 0 ? (
            <p className="text-xs text-[var(--brand-text-muted)] mb-2">{t('attendance.no_upcoming_visits')}</p>
          ) : (
            <ul className="space-y-1.5 mb-2">
              {form.visits.map((v, i) => (
                <li key={`${v.start}-${v.end}-${i}`} className="flex items-center justify-between gap-2 text-xs bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded px-2 py-1.5">
                  <span>{formatOneOffRange(v.start, v.end, effectiveZone || 'UTC', formatLocale)}</span>
                  {canEdit && (
                    <button type="button" aria-label={t('attendance.remove_visit_index', { index: i + 1 })} onClick={() => removeOneOff('visits', i)} className="text-[var(--brand-text-muted)] hover:text-red-400">
                      <Trash2 size={13} />
                    </button>
                  )}
                </li>
              ))}
            </ul>
          )}
          {canEdit && (
            <div className="flex flex-col gap-1.5">
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-1.5">
                <input
                  type="datetime-local"
                  aria-label={t('attendance.visit_start_zone', { zone: effectiveZone || t('attendance.local_time') })}
                  value={visitStart}
                  onChange={e => setVisitStart(e.target.value)}
                  className="bg-[var(--brand-input-bg)] text-[var(--brand-text-primary)] border border-[var(--brand-card-border)] rounded px-2 py-1 text-xs"
                />
                <input
                  type="datetime-local"
                  aria-label={t('attendance.visit_end_zone', { zone: effectiveZone || t('attendance.local_time') })}
                  value={visitEnd}
                  onChange={e => setVisitEnd(e.target.value)}
                  className="bg-[var(--brand-input-bg)] text-[var(--brand-text-primary)] border border-[var(--brand-card-border)] rounded px-2 py-1 text-xs"
                />
              </div>
              <button
                type="button"
                onClick={() => addOneOff('visits')}
                className="self-start inline-flex items-center gap-1 text-xs px-2.5 py-1.5 rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-input-bg)] hover:border-[var(--brand-primary)]"
              >
                <Plus size={12} /> {t('attendance.add_visit')}
              </button>
            </div>
          )}
        </div>

        <div className="rounded-md border border-[var(--brand-card-border)] p-3 bg-[var(--brand-content-bg)]/40">
          <h3 className="text-sm font-semibold mb-1">{t('attendance.time_away')} {effectiveZone && `(${effectiveZone})`}</h3>
          <p className="text-xs text-[var(--brand-text-muted)] mb-2">
            {t('attendance.days_or_hours_nobody_will_be_there')}
          </p>
          {form.away.length === 0 ? (
            <p className="text-xs text-[var(--brand-text-muted)] mb-2">{t('attendance.no_upcoming_absences')}</p>
          ) : (
            <ul className="space-y-1.5 mb-2">
              {form.away.map((a, i) => (
                <li key={`${a.start}-${a.end}-${i}`} className="flex items-center justify-between gap-2 text-xs bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded px-2 py-1.5">
                  <span>{formatOneOffRange(a.start, a.end, effectiveZone || 'UTC', formatLocale)}</span>
                  {canEdit && (
                    <button type="button" aria-label={t('attendance.remove_absence_index', { index: i + 1 })} onClick={() => removeOneOff('away', i)} className="text-[var(--brand-text-muted)] hover:text-red-400">
                      <Trash2 size={13} />
                    </button>
                  )}
                </li>
              ))}
            </ul>
          )}
          {canEdit && (
            <div className="flex flex-col gap-1.5">
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-1.5">
                <input
                  type="datetime-local"
                  aria-label={t('attendance.absence_start_zone', { zone: effectiveZone || t('attendance.local_time') })}
                  value={awayStart}
                  onChange={e => setAwayStart(e.target.value)}
                  className="bg-[var(--brand-input-bg)] text-[var(--brand-text-primary)] border border-[var(--brand-card-border)] rounded px-2 py-1 text-xs"
                />
                <input
                  type="datetime-local"
                  aria-label={t('attendance.absence_end_zone', { zone: effectiveZone || t('attendance.local_time') })}
                  value={awayEnd}
                  onChange={e => setAwayEnd(e.target.value)}
                  className="bg-[var(--brand-input-bg)] text-[var(--brand-text-primary)] border border-[var(--brand-card-border)] rounded px-2 py-1 text-xs"
                />
              </div>
              <button
                type="button"
                onClick={() => addOneOff('away')}
                className="self-start inline-flex items-center gap-1 text-xs px-2.5 py-1.5 rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-input-bg)] hover:border-[var(--brand-primary)]"
              >
                <Plus size={12} /> {t('attendance.add_absence')}
              </button>
            </div>
          )}
        </div>
      </div>

      {error && (
        <p role="alert" className="mb-3 text-sm text-red-400">
          {error}
        </p>
      )}

      {canEdit && (
        <div className="flex items-center gap-3 flex-wrap">
          <Button variant="primary" icon={Save} loading={saveMutation.isPending} onClick={handleSave}>
            {t('attendance.save_attended_hours')}
          </Button>
          {saved && (
            <span className="flex items-center gap-1 text-green-400 text-sm">
              <CheckCircle size={14} /> {t('general.saved')}
            </span>
          )}
        </div>
      )}
    </fieldset>
  )
}
