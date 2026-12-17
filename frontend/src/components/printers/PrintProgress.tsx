import { useTranslation } from '../../contexts/I18nContext'
interface PrintProgressProps {
  age?: string
  percent: unknown
  remainingMinutes: unknown
}

export default function PrintProgress({ percent, remainingMinutes, age = '' }: PrintProgressProps) {
  const { t } = useTranslation()
  const progress = typeof percent === 'number' && Number.isFinite(percent) && percent >= 0 && percent <= 100 ? percent : null
  const minutes = typeof remainingMinutes === 'number' && Number.isFinite(remainingMinutes) && remainingMinutes >= 0 ? Math.round(remainingMinutes) : null
  const hours = minutes === null ? null : Math.floor(minutes / 60)
  const remaining = minutes === null ? t('live.time_unknown')
    : minutes < 60 ? t('live.minutes', { count: minutes, minutes })
    : t('live.hours', { count: hours, hours, minutes: minutes % 60 })
  const tone = age ? 'text-[var(--brand-text-muted)]' : 'text-[var(--brand-text-secondary)]'
  return <div>
    <div className={`printer-number flex flex-wrap items-center justify-between gap-x-3 gap-y-1 text-xs mb-2 ${tone} [overflow-wrap:anywhere]`}>
      <span>{progress === null ? t('floor.unknown') : `${progress}%${age}`}</span>
      <span className={tone}>{minutes !== null && age ? t('live.remaining_age', { remaining, age }) : remaining}</span>
    </div>
    {progress !== null && <div role="progressbar" aria-label={age ? t('live.progress', { percent: progress, age }) : t('floor.progress')} aria-valuemin={0} aria-valuemax={100} aria-valuenow={progress} aria-valuetext={age ? `${progress}%${age}` : undefined} className="w-full bg-[var(--brand-card-border)] rounded-full h-2 overflow-hidden">
      <div className="bg-green-500 h-2 rounded-full" style={{ width: `${progress}%` }} />
    </div>}
  </div>
}
