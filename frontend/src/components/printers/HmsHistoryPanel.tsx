import type { Translate } from '../../i18n/translate'
import { useTranslation } from '../../contexts/I18nContext'
import PageState from '../ui/PageState'
import { useState, useEffect, useRef } from 'react'
import { X } from 'lucide-react'
import toast from 'react-hot-toast'
import { canDo } from '../../permissions'
import { printers, printerTelemetry } from '../../api'

import type { HmsHistoryResponse } from '../../types'
import { parseServerDate } from '../../utils/shared'

function severityLabel(value: string, t: Translate) {
  switch (value) {
    case 'critical': return t('alerts.critical')
    case 'warning': return t('alerts.warning')
    case 'error': return t('common.error')
    case 'info': return t('alerts.info')
    case 'unknown': return t('common.unknown')
    default: return value
  }
}

const SEVERITY_COLORS: Record<string, string> = {
  critical: 'bg-red-600/10 text-red-400/80',
  error: 'bg-orange-600/10 text-orange-400/80',
  warning: 'bg-yellow-600/10 text-yellow-400/80',
  info: 'bg-blue-600/10 text-blue-400/80',
}

interface HmsHistoryPanelProps {
  printerId: number
  apiType?: string | null
  readOnly?: boolean
  onClose?: () => void
}

export default function HmsHistoryPanel({ printerId, apiType, readOnly = false, onClose }: HmsHistoryPanelProps) {
  const { t, formatLocale } = useTranslation()
  const [data, setData] = useState<HmsHistoryResponse>({ entries: [], frequency: {}, total: 0 })
  const [days, setDays] = useState(30)
  const [loading, setLoading] = useState(true)
  const [clearing, setClearing] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const generation = useRef(0)
  const clearPending = useRef(false)
  const canClear = !readOnly && canDo('printers.edit')

  useEffect(() => {
    generation.current += 1
    setData({ entries: [], frequency: {}, total: 0 })
    loadData()
    return () => { generation.current += 1 }
  }, [printerId, days])

  const loadData = async () => {
    const requestGeneration = generation.current
    setLoading(true)
    setError(null)
    try {
      const result = await printerTelemetry.hmsHistory(printerId, days)
      if (requestGeneration !== generation.current) return
      setData(result || { entries: [], frequency: {}, total: 0 })
    } catch {
      if (requestGeneration !== generation.current) return
      setError(t('service.could_not_load_hms_history_please'))
    } finally {
      if (requestGeneration === generation.current) setLoading(false)
    }
  }

  const formatDate = (d: string) => parseServerDate(d).toLocaleString(formatLocale, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })

  // Top recurring errors
  const topErrors = Object.entries(data.frequency || {})
    .sort(([, a], [, b]) => b - a)
    .slice(0, 5)

  return (
    <div className="rounded-md p-4" style={{ backgroundColor: 'var(--brand-card-bg)', border: '1px solid var(--brand-sidebar-border)' }}>
      <div className="flex items-center justify-between mb-3">
        <h4 className="text-sm font-semibold" style={{ color: 'var(--brand-text-primary)' }}>{t('service.hms_error_history')}</h4>
        <div className="flex items-center gap-2">
          {[7, 30, 90].map(d => (
            <button
              key={d}
              onClick={() => setDays(d)}
              className={`px-2 py-1 rounded-md text-xs transition-colors ${days === d ? 'bg-[var(--brand-primary)] text-white' : 'bg-[var(--brand-card-bg)] text-[var(--brand-text-secondary)] hover:bg-[var(--brand-card-border)]'}`}
            >
              {t('service.value_d', { value: d })}
            </button>
          ))}
          {canClear && !error && apiType === 'bambu' && data.total > 0 && (
            <button
              onClick={async () => {
                if (!canClear || clearPending.current) return
                const requestGeneration = generation.current
                clearPending.current = true
                setClearing(true)
                try {
                  await printers.clearErrors(printerId)
                  if (requestGeneration === generation.current) await loadData()
                } catch {
                  if (requestGeneration === generation.current) toast.error(t('service.clear_errors_failed_please_try_again'))
                } finally {
                  clearPending.current = false
                  setClearing(false)
                }
              }}
              disabled={clearing}
              className="px-2 py-1 rounded-md text-xs bg-red-600/20 text-red-400 hover:bg-red-600/30 transition-colors disabled:opacity-50"
            >
              {clearing ? t('service.clearing') : t('service.clear_errors')}
            </button>
          )}
          {onClose && (
            <button aria-label={t('service.close_hms_history')} onClick={onClose} className="ml-2 text-[var(--brand-text-muted)] hover:text-[var(--brand-text-primary)] text-xs"><X size={12} /></button>
          )}
        </div>
      </div>

      {loading ? (
        <PageState kind="loading" className="text-center py-8 text-[var(--brand-text-muted)] text-sm">{t('common.loading')}</PageState>
      ) : error ? (
        <div><p role="alert">{error}</p><button onClick={loadData}>{t('common.retry')}</button></div>
      ) : data.total === 0 ? (
        <div className="text-center py-8 text-[var(--brand-text-muted)] text-sm">{t('service.no_hms_errors_in_the_last', { count: days })}</div>
      ) : (
        <div className="space-y-3">
          {/* Frequency summary */}
          {topErrors.length > 0 && (
            <div>
              <span className="text-xs text-[var(--brand-text-muted)] font-semibold">{t('service.top_recurring_count_total', { count: Object.values(data.frequency).reduce((sum, count) => sum + count, 0) })}</span>
              <div className="mt-1 space-y-1">
                {topErrors.map(([code, count]) => {
                  const entry = data.entries.find(e => e.code === code && e.source !== 'bambu_notice')
                  return (
                    <div key={code} className="flex items-center justify-between text-xs py-1">
                      <span className="text-[var(--brand-text-secondary)] truncate mr-2">{entry?.message || code}</span>
                      <span className="text-[var(--brand-text-muted)] shrink-0">{count}x</span>
                    </div>
                  )
                })}
              </div>
            </div>
          )}

          {/* Recent entries */}
          <div>
            <span className="text-xs text-[var(--brand-text-muted)] font-semibold">{t('service.recent_printer_codes')}</span>
            <div className="mt-1 space-y-1 max-h-48 overflow-y-auto">
              {data.entries.slice(0, 20).map(e => (
                <div key={e.id} className="flex items-center gap-2 text-xs py-1 border-b border-[var(--brand-card-border)]">
                  <span className={`px-1.5 py-0.5 rounded-md text-[10px] ${SEVERITY_COLORS[e.severity] || SEVERITY_COLORS.info}`}>
                    {t.locale === 'en' ? e.severity : severityLabel(e.severity, t)}
                  </span>
                  <span className="text-[var(--brand-text-secondary)] truncate flex-1">{e.message || e.code}</span>
                  <span className="text-[var(--brand-text-muted)] shrink-0">{formatDate(e.occurred_at)}</span>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
