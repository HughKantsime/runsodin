import { Copy, Plus, Trash2 } from 'lucide-react'
import type { AttendedHoursConfig, AttendedHoursDay } from '../../api/system'
import { useTranslation } from '../../contexts/I18nContext'
import { localizedDays, MAX_WINDOWS_PER_DAY, WEEKDAY_KEYS } from '../../utils/attendedHours'

type Weekly = AttendedHoursConfig['weekly']

type Props = {
  value: Weekly
  onChange: (days: Partial<Weekly>) => void
  disabled: boolean
  idPrefix: string
  emptyLabel?: string
}

export default function WeeklyHoursEditor({ value, onChange, disabled, idPrefix, emptyLabel }: Props) {
  const { t } = useTranslation()
  const days = localizedDays(t.locale)
  const updateWindow = (day: AttendedHoursDay, index: number, endIdx: 0 | 1, time: string) => {
    const windows = value[day].map(([start, end], i): [string, string] =>
      i !== index ? [start, end] : endIdx === 0 ? [time, end] : [start, time])
    onChange({ [day]: windows })
  }

  const addWindow = (day: AttendedHoursDay) => {
    const existing = value[day]
    if (existing.length >= MAX_WINDOWS_PER_DAY) return
    const next: [string, string] = existing.length ? ['18:00', '20:00'] : ['09:00', '17:00']
    onChange({ [day]: [...existing, next] })
  }

  const removeWindow = (day: AttendedHoursDay, index: number) =>
    onChange({ [day]: value[day].filter((_, i) => i !== index) })

  const copyToWeekdays = () => {
    const source = WEEKDAY_KEYS.map(day => value[day]).find(windows => windows.length) || []
    const weekly: Partial<Weekly> = {}
    for (const day of WEEKDAY_KEYS) {
      if (JSON.stringify(value[day]) !== JSON.stringify(source)) weekly[day] = source
    }
    onChange(weekly)
  }

  return (
    <div className="mb-5">
      <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
        <h3 className="text-sm font-semibold text-[var(--brand-text-primary)]">{t('attendance.weekly_hours')}</h3>
        {!disabled && (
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
          const windows = value[key]
          return (
            <div
              key={key}
              data-testid={`${idPrefix}-day-${key}`}
              className="flex flex-col sm:flex-row sm:items-start gap-2 p-2.5 rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-content-bg)]/50"
            >
              <div className="w-24 shrink-0 text-sm font-medium pt-1">{label}</div>
              <div className="flex-1 flex flex-wrap items-center gap-2">
                {windows.length === 0 && (
                  <span className="text-xs text-[var(--brand-text-muted)] py-1">{emptyLabel ?? t('attendance.unattended_all_day')}</span>
                )}
                {windows.map(([start, end], idx) => (
                  <div key={`${key}-${idx}`} className="flex flex-wrap items-center gap-1.5 bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-2 py-1">
                    <input
                      type="time"
                      aria-label={t('attendance.label_window_index_start', { label, index: idx + 1 })}
                      disabled={disabled}
                      value={start}
                      onChange={e => updateWindow(key, idx, 0, e.target.value)}
                      className="bg-transparent text-sm text-[var(--brand-text-primary)]"
                    />
                    <span className="text-xs text-[var(--brand-text-muted)]">{t('service.to')}</span>
                    <input
                      type="time"
                      id={`${idPrefix}-${key}-${idx}-end`}
                      aria-label={t('attendance.label_window_index_end', { label, index: idx + 1 })}
                      disabled={disabled || end === '24:00'}
                      value={end === '24:00' ? '00:00' : end}
                      onChange={e => updateWindow(key, idx, 1, e.target.value)}
                      className="bg-transparent text-sm text-[var(--brand-text-primary)]"
                    />
                    <label className="text-xs">
                      <input type="checkbox" checked={end === '24:00'} disabled={disabled}
                        aria-describedby={`${idPrefix}-${key}-${idx}-end`}
                        onChange={e => updateWindow(key, idx, 1, e.target.checked ? '24:00' : '23:59')} /> {t('attendance.until_midnight')}
                    </label>
                    {!disabled && (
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
                {!disabled && windows.length < MAX_WINDOWS_PER_DAY && (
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
  )
}
