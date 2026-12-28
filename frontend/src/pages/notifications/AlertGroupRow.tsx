import AlertCondition from '../../components/notifications/AlertCondition'
import { useTranslation } from '../../contexts/I18nContext'
import { alertMessage, alertTitle } from '../../utils/alertMessage'
import { useId, useState, type ReactNode } from 'react'
import { Check, ChevronDown, X } from 'lucide-react'
import CompletionSummary from '../../components/jobs/CompletionSummary'
import { formatDate } from '../../utils/shared'
import type { Alert } from '../../types/notification'
import type { AlertGroup } from './alertGroups'

interface Props {
  group: AlertGroup<Alert>
  icon: ReactNode
  borderClass: string
  initiallyOpen: boolean
  busy: boolean
  onMarkRead: (ids: number[]) => void
  onDismiss: (ids: number[]) => void
  /** Existing per-alert action buttons, reused for each member. */
  renderActions: (alert: Alert) => ReactNode
  /** Existing per-alert extras (reject form), reused for each member. */
  renderExtra: (alert: Alert) => ReactNode
}

export default function AlertGroupRow({ group, icon, borderClass, initiallyOpen, busy, onMarkRead, onDismiss, renderActions, renderExtra }: Props) {
  const { t, formatLocale } = useTranslation()
  const [open, setOpen] = useState(initiallyOpen)
  const panelId = useId()
  const { newest, oldest, alerts, anyUnread } = group
  const count = alerts.length
  const unreadIds = alerts.filter(a => !a.is_read).map(a => a.id)
  const liveIds = alerts.filter(a => !a.is_dismissed).map(a => a.id)
  const summary = (newest.metadata_json as any)?.summary

  return (
    <div
      className={`rounded-md border border-l-4 ${borderClass} transition-all ${anyUnread ? 'ring-1 ring-[var(--brand-primary)]/20' : ''}`}
      style={{
        backgroundColor: 'var(--brand-card-bg)',
        borderColor: 'var(--brand-sidebar-border)',
        opacity: anyUnread ? 1 : 0.7,
      }}
    >
      <div className="p-4">
        <div className="flex flex-col sm:flex-row items-start justify-between gap-3">
          <div className="flex gap-3 min-w-0 max-w-full flex-1">
            {icon}
            <div className="min-w-0 flex-1">
              <div className="flex items-start gap-2">
                <div
                  className={`text-sm font-semibold break-words min-w-0 ${open ? '' : 'line-clamp-2'}`}
                  style={{ color: 'var(--brand-text-primary)' }}
                  title={alertTitle(newest, t)}
                >
                  {alertTitle(newest, t)}
                </div>
                <span
                  className="shrink-0 text-[10px] font-semibold px-1.5 py-0.5 rounded-md"
                  style={{ backgroundColor: 'var(--brand-sidebar-bg)', color: 'var(--brand-text-secondary)' }}
                  title={t('alerts.count', { count })}
                >
                  {`x${count}`}
                </span>
              </div>
              {summary && <CompletionSummary summary={summary} />}
              {!open && <AlertCondition active={newest.condition_active} />}
              {newest.message && (
                <p className="text-xs mt-1 leading-relaxed [overflow-wrap:anywhere]" style={{ color: 'var(--brand-text-secondary)' }}>
                  {alertMessage(newest, t)}
                </p>
              )}
              <div className="flex flex-wrap items-center gap-3 mt-2">
                <span className="text-[10px]" style={{ color: 'var(--brand-text-muted)' }}>
                  {t('alerts.range', { first: formatDate(oldest.created_at, formatLocale), last: formatDate(newest.created_at, formatLocale) })}
                </span>
                {newest.printer_name && (
                  <span className="text-[10px] px-1.5 py-0.5 rounded-md" style={{
                    backgroundColor: 'var(--brand-sidebar-bg)',
                    color: 'var(--brand-text-muted)',
                  }}>
                    {newest.printer_name}
                  </span>
                )}
              </div>
            </div>
          </div>

          <div className="flex items-center gap-1 shrink-0">
            {unreadIds.length > 0 && (
              <button
                onClick={() => onMarkRead(unreadIds)}
                disabled={busy}
                aria-label={t('alerts.group_read', { count: unreadIds.length })}
                title={t('alerts.group_read', { count: unreadIds.length })}
                className="p-1.5 rounded-md transition-colors hover:bg-[var(--brand-input-bg)] text-[var(--brand-text-muted)] disabled:opacity-50"
              >
                <Check size={14} />
              </button>
            )}
            {liveIds.length > 0 && (
              <button
                onClick={() => onDismiss(liveIds)}
                disabled={busy}
                aria-label={t('alerts.group_dismiss', { count: liveIds.length })}
                title={t('alerts.group_dismiss', { count: liveIds.length })}
                className="p-1.5 rounded-md transition-colors hover:bg-red-900/50 text-[var(--brand-text-muted)] hover:text-red-400 disabled:opacity-50"
              >
                <X size={14} />
              </button>
            )}
            <button
              onClick={() => setOpen(o => !o)}
              aria-expanded={open}
              aria-controls={panelId}
              aria-label={open ? t('alerts.group_hide', { count }) : t('alerts.group_show', { count })}
              title={open ? t('alerts.hide') : t('alerts.show')}
              className="p-1.5 rounded-md transition-colors hover:bg-[var(--brand-input-bg)] text-[var(--brand-text-muted)]"
            >
              <ChevronDown size={14} className={open ? 'rotate-180 transition-transform' : 'transition-transform'} />
            </button>
          </div>
        </div>
      </div>
      {open && (
        <ul id={panelId} className="border-t divide-y" style={{ borderColor: 'var(--brand-sidebar-border)' }}>
          {alerts.map(a => (
            <li key={a.id}>
              <div className="flex flex-col sm:flex-row items-start sm:items-center justify-between gap-3 px-4 py-2" style={{ opacity: a.is_read ? 0.7 : 1 }}>
                <div className="min-w-0 flex-1">
                  <span className="text-[10px]" style={{ color: 'var(--brand-text-muted)' }}>
                    {formatDate(a.created_at, formatLocale)}
                  </span>
                  <AlertCondition active={a.condition_active} />
                  {a.message && (
                    <p className="text-xs leading-relaxed [overflow-wrap:anywhere]" style={{ color: 'var(--brand-text-secondary)' }}>
                      {alertMessage(a, t)}
                    </p>
                  )}
                </div>
                {renderActions(a)}
              </div>
              {renderExtra(a)}
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
