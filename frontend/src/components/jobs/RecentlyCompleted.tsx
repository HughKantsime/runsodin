import { failureLabel } from './jobUtils'
import { useTranslation } from '../../contexts/I18nContext'
import type { Translate } from '../../i18n/translate'
import PageState from '../ui/PageState'
import { displayName } from '../../utils/displayName'
import { useEffect, useState } from 'react'
import { CheckCircle, XCircle, History, AlertTriangle, ImageOff } from 'lucide-react'
import type { RecentTerminalJob } from '../../types'
import { parseServerDate } from '../../utils/shared'

function Thumbnail({ job }: { job: RecentTerminalJob }) {
  const { t } = useTranslation()
  const [failed, setFailed] = useState(false)
  useEffect(() => setFailed(false), [job.thumbnail_data])
  const safe = job.thumbnail_data?.startsWith('data:image/png;base64,') || job.thumbnail_data?.startsWith('data:image/jpeg;base64,')
  return safe && !failed
    ? <img src={job.thumbnail_data!} alt={t('recent.thumbnail', { name: displayName(job, t('common.unnamed_print')) })} className="w-16 h-16 object-contain rounded bg-[var(--brand-content-bg)] shrink-0" onError={() => setFailed(true)} />
    : <div className="w-16 h-16 rounded bg-[var(--brand-content-bg)] flex items-center justify-center shrink-0" aria-label={t('recent.no_thumb')}><ImageOff size={20} className="text-[var(--brand-text-muted)]" /></div>
}

function duration(seconds: number | null, t: Translate, locale?: string) {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return t('recent.duration')
  if (locale) {
    const unit = seconds < 60 ? 'second' : seconds < 3600 ? 'minute' : 'hour'
    const value = seconds < 60 ? Math.round(seconds) : seconds < 3600 ? Math.round(seconds / 60) : seconds / 3600
    return new Intl.NumberFormat(locale, { style: 'unit', unit, unitDisplay: 'narrow', maximumFractionDigits: 2 }).format(value)
  }
  if (seconds === 0) return '0s'
  if (seconds < 60) return `${Math.round(seconds)}s`
  if (seconds < 3600) return `${Math.round(seconds / 60)}m`
  return `${Number((seconds / 3600).toFixed(2))}h`
}

export default function RecentlyCompleted({ jobs = [], loading = false, error = false, onRetry }: { jobs?: RecentTerminalJob[]; loading?: boolean; error?: boolean; onRetry?: () => void }) {
  const { t, formatLocale } = useTranslation()
  return <section className="mt-6" aria-label={t('recent.title')}>
    <h3 className="text-sm font-display font-semibold text-[var(--brand-text-secondary)] mb-3 flex items-center gap-2"><History size={14} />{t('recent.completed')}</h3>
    {loading ? <p role="status" className="text-sm text-[var(--brand-text-muted)]">{t('recent.loading')}</p>
      : error ? <PageState kind="error" role="alert" className="text-sm text-red-400">{t('recent.error')} {onRetry && <button type="button" onClick={() => onRetry()} className="underline">{t('common.retry')}</button>}</PageState>
      : jobs.length === 0 ? <p className="text-sm text-[var(--brand-text-muted)]">{t('recent.empty')}</p>
      : <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-2">{jobs.map(job => <article key={job.id} className={`bg-[var(--brand-card-bg)] rounded-md border p-3 flex gap-3 ${job.status === 'failed' ? 'border-red-900/50' : 'border-[var(--brand-card-border)]'}`}>
        <Thumbnail job={job} />
        <div className="min-w-0 flex-1">
          <div className="flex items-center justify-between mb-1 gap-1"><span className="text-sm font-medium truncate" title={displayName(job, t('common.unnamed_print'))}>{displayName(job, t('common.unnamed_print'))}</span>{job.status === 'completed' ? <CheckCircle size={14} className="text-green-400 shrink-0" aria-label={t('jobs.completed')} /> : <XCircle size={14} className="text-red-400 shrink-0" aria-label={t('jobs.failed')} />}</div>
          <div className="text-xs text-[var(--brand-text-muted)]">{job.printer_name || t('recent.printer')} · {duration(job.duration_seconds, t, formatLocale)}</div>
          {job.model_name && <div className="text-xs text-[var(--brand-text-muted)] truncate">{job.model_name}</div>}
          <div className="text-xs text-[var(--brand-text-muted)]">{job.actual_end ? <time dateTime={job.actual_end}>{parseServerDate(job.actual_end).toLocaleString(formatLocale)}</time> : t('recent.time')}</div>
          {job.fail_reason && <div className="text-xs text-red-400 mt-1 truncate flex items-center gap-1" title={t.locale === 'en' ? job.fail_reason.replace(/_/g, ' ') : failureLabel(job.fail_reason, t)}><AlertTriangle size={10} className="shrink-0" />{t.locale === 'en' ? job.fail_reason.replace(/_/g, ' ') : failureLabel(job.fail_reason, t)}</div>}
        </div>
      </article>)}</div>}
  </section>
}
