import useUnreadAlerts from '../../hooks/useUnreadAlerts'
import AlertCondition from '../../components/notifications/AlertCondition'
import { useTranslation } from '../../contexts/I18nContext'
import { alertMessage, alertTitle } from '../../utils/alertMessage'
import { useFoundry } from '../../hooks/themePreferences'
import PageState from '../../components/ui/PageState'
import CompletionSummary from '../../components/jobs/CompletionSummary'
import { useState, useEffect, useCallback, useRef } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { alertTypeIcons } from '../../components/notifications/alertTypeIcons'
import { Bell, Check, X, Trash2, ExternalLink, CheckCircle, XCircle, AlertOctagon, AlertTriangle, Info, Mail } from 'lucide-react'
import toast from 'react-hot-toast'
import { alerts as alertsApi, approveJob, rejectJob, fetchAPI, printers as printersApi } from '../../api'
import { getCurrentUser } from '../../permissions'
import { formatDate } from '../../utils/shared'
import { PageHeader, Button, EmptyState } from '../../components/ui'
import ScrollTabs from '../../components/ui/ScrollTabs'
import { alertTypeLabels, type AlertType, type AlertListParams } from '../../types/notification'
import AlertGroupRow from './AlertGroupRow'
import AlertTitle from './AlertTitle'
import { groupAlerts } from './alertGroups'

import { activeControl, useControlDeadlines, controlLabel, pendingMessage, unavailableMessage, type ControlReceipt } from '../../utils/printControl'

const BACKUP_SETTINGS_KINDS = new Set(['backup_failed', 'database_integrity'])

const VISION_ALERT_TYPES = new Set([
  'spaghetti_detected', 'first_layer_issue', 'detachment_detected',
])

interface DigestStatusEntry {
  window_ended_at: string
  status: string
  sent_at: string
  claimed: boolean
}

function DigestStatusStrip() {
  const { t, formatLocale } = useTranslation()
  // v1.8.8: surface the last quiet-hours digest delivery outcome so
  // operators see at-a-glance whether last night's digest landed.
  const { data } = useQuery<{ user_digest: DigestStatusEntry | null; org_digest: DigestStatusEntry | null }>({
    queryKey: ['digest-status'],
    queryFn: () => fetchAPI('/alerts/digest-status'),
    refetchInterval: 5 * 60 * 1000,
  })
  if (!data) return null
  const u = data.user_digest
  if (!u) return null
  const isFailed = (u.status || '').startsWith('failed')
  const isSent = u.status === 'sent'
  const tone = isFailed
    ? 'border-red-500/40 bg-red-500/10 text-red-200'
    : isSent
    ? 'border-emerald-500/30 bg-emerald-500/5 text-emerald-200'
    : 'border-amber-500/30 bg-amber-500/5 text-amber-200'
  const time = formatDate(u.window_ended_at, formatLocale)
  const label = isFailed
    ? t('alerts.digest_failed', { time, error: u.status.replace('failed:', '') })
    : isSent ? t('alerts.delivered', { time }) : t('alerts.digest', { time, status: u.status })
  return (
    <div className={`mb-4 flex items-start gap-2 px-3 py-2 rounded-md border text-sm ${tone}`}>
      <Mail size={14} className="mt-0.5 shrink-0" />
      <span>{label}</span>
    </div>
  )
}

const SEVERITY_ICONS = {
  critical: AlertOctagon,
  warning: AlertTriangle,
  info: Info,
}

const SEVERITY_ICON_COLORS = {
  critical: 'text-red-500',
  warning: 'text-amber-500',
  info: 'text-green-500',
}

const SEVERITY_STYLES = {
  critical: { bg: 'border-l-red-500' },
  warning: { bg: 'border-l-amber-500' },
  info: { bg: 'border-l-green-500' },
}

export default function Alerts() {
  const { t, formatLocale } = useTranslation()
  const tabs = [
    { key: 'all', label: t('alerts.all') },
    { key: 'unread', label: t('alerts.unread') },
    { key: 'critical', label: t('alerts.critical') },
    { key: 'warning', label: t('alerts.warning') },
    { key: 'info', label: t('alerts.info') },
    { key: 'dismissed', label: t('alerts.dismissed') },
  ]
  const typeLabels: Record<AlertType, string> = {
    print_started: t('alert_type.print_started'),
    print_complete: t('alert_type.print_complete'),
    print_failed: t('alert_type.print_failed'),
    print_paused: t('alert_type.print_paused'),
    print_cancelled: t('alert_type.print_cancelled'),
    printer_error: t('alert_type.printer_error'),
    printer_offline: t('alert_type.printer_offline'),
    spool_low: t('alerts.spool_low'),
    maintenance_overdue: t('alert_type.maintenance_overdue'),
    job_submitted: t('alert_type.job_submitted'),
    job_approved: t('alert_type.job_approved'),
    job_rejected: t('alert_type.job_rejected'),
    spaghetti_detected: t('alert_type.spaghetti_detected'),
    first_layer_issue: t('alert_type.first_layer_issue'),
    detachment_detected: t('alert_type.detachment_detected'),
    first_layer_done: t('alert_type.first_layer_done'),
    bed_cooled: t('alert_type.bed_cooled'),
    queue_added: t('alert_type.queue_added'),
    queue_skipped: t('alert_type.queue_skipped'),
    queue_failed_start: t('alert_type.queue_failed_start'),
    audit_integrity: t('alert_type.audit_integrity'),
    system: t('alert_type.system'),
  }
  const foundry = useFoundry()
  const [searchParams, setSearchParams] = useSearchParams()
  const typeParam = searchParams.get('alert_type')
  const alertType = typeParam && Object.prototype.hasOwnProperty.call(alertTypeLabels, typeParam) ? typeParam as AlertType : undefined
  const [alerts, setAlerts] = useState([])
  const controlPrinters = useQuery({
    queryKey: ['printers', 'alert-controls'], queryFn: () => printersApi.list(),
    enabled: alerts.some(a => VISION_ALERT_TYPES.has(a.alert_type) && a.printer_id), refetchInterval: 5000,
  })
  useControlDeadlines(controlPrinters.data)
  const printerFor = (alert) => controlPrinters.data?.find(p => p.id === alert.printer_id)
  const [deletingIds, setDeletingIds] = useState<Set<number>>(new Set())
  const listGeneration = useRef(0)
  const deletedIds = useRef(new Set<number>())
  const pendingDeletes = useRef(new Set<number>())
  const canDelete = ['operator', 'admin'].includes(getCurrentUser()?.role ?? '')
  const [rejectingAlertJobId, setRejectingAlertJobId] = useState(null)
  const [rejectReason, setRejectReason] = useState('')
  const [actionLoading, setActionLoading] = useState(null)
  const [loading, setLoading] = useState(true)
  const activeTab = searchParams.get('filter') || 'all'
  const dashboard = activeTab === 'dashboard' || activeTab === 'current'
  const reloadOnChange = dashboard || activeTab === 'unread'
  if (dashboard) tabs.push({ key: activeTab, label: t('nav.dashboard') })
  const [hasMore, setHasMore] = useState(false)
  const [offset, setOffset] = useState(0)
  const LIMIT = 25

  const updateSearchParams = useCallback((updates: Record<string, string>) => {
    setSearchParams(prev => {
      const next = new URLSearchParams(prev)
      Object.entries(updates).forEach(([key, value]) => {
        if (value && value !== '' && !(key === 'filter' && value === 'all')) {
          next.set(key, value)
        } else {
          next.delete(key)
        }
      })
      return next
    }, { replace: true })
  }, [setSearchParams])

  const loadAlerts = async (reset = false) => {
    const generation = ++listGeneration.current
    try {
      setLoading(true)
      const newOffset = reset ? 0 : offset
      const params: AlertListParams = { limit: LIMIT, offset: newOffset }

      if (alertType) params.alert_type = alertType

      // The server hides dismissed alerts by default; the Dismissed tab lists only them.
      if (dashboard) {
        params.dashboard = true
        if (activeTab === 'current') params.current_only = true
      } else if (activeTab === 'unread') {
        params.is_read = false
      } else if (activeTab === 'dismissed') {
        params.is_dismissed = true
      } else if (['critical', 'warning', 'info'].includes(activeTab)) {
        params.severity = activeTab as AlertListParams['severity']
      }

      const response = await alertsApi.list(params)
      if (generation !== listGeneration.current) return
      const data = response.filter(alert => !deletedIds.current.has(alert.id))
      if (reset) {
        setAlerts(data)
        setOffset(LIMIT)
      } else {
        setAlerts(prev => [...prev, ...data])
        setOffset(prev => prev + LIMIT)
      }
      setHasMore(data.length === LIMIT)
    } catch (err: any) {
      console.error('Failed to load alerts:', err)
    } finally {
      if (generation === listGeneration.current) setLoading(false)
    }
  }

  useEffect(() => {
    const refresh = () => { void loadAlerts(true) }
    refresh()
    // These lists lose rows when the bell or another view marks alerts read.
    if (!reloadOnChange) return
    window.addEventListener('odin:alerts-changed', refresh)
    return () => window.removeEventListener('odin:alerts-changed', refresh)
  }, [activeTab, alertType, reloadOnChange])

  const handleTabChange = useCallback((tab) => {
    updateSearchParams({ filter: tab })
  }, [updateSearchParams])

  const handleMarkRead = async (alertId) => {
    try {
      await alertsApi.markRead(alertId)
      window.dispatchEvent(new Event('odin:alerts-changed'))
      if (!reloadOnChange) setAlerts(prev => prev.map(a => a.id === alertId ? { ...a, is_read: true } : a))
    } catch (err: any) {
      toast.error(t('alerts.read_failed'))
    }
  }

  const handleDelete = async (alertId: number) => {
    if (!canDelete || pendingDeletes.current.has(alertId)) return
    pendingDeletes.current.add(alertId)
    setDeletingIds(new Set(pendingDeletes.current))
    try {
      const receipt = await alertsApi.remove(alertId)
      if (receipt?.status !== 'ok' || receipt.alert_id !== alertId) throw new Error('Deletion was not confirmed')
      deletedIds.current.add(alertId)
      setAlerts(prev => prev.filter(alert => alert.id !== alertId))
      setOffset(prev => Math.max(0, prev - 1))
      window.dispatchEvent(new Event('odin:alerts-changed'))
    } catch {
      toast.error(t('alerts.delete_failed'))
    } finally {
      pendingDeletes.current.delete(alertId)
      setDeletingIds(new Set(pendingDeletes.current))
    }
  }

  const handleDismiss = async (alertId) => {
    if (groupBusyRef.current) return   // a group action is dismissing these: never count one twice
    try {
      await alertsApi.dismiss(alertId)
      setAlerts(prev => prev.filter(a => a.id !== alertId))
      // The server no longer lists it: keep the next page's offset aligned.
      setOffset(prev => Math.max(0, prev - 1))
      window.dispatchEvent(new Event('odin:alerts-changed'))
    } catch (err: any) {
      toast.error(t('alerts.dismiss_failed'))
    }
  }

  // v1.8.8: one-click "false alarm — resume print" on a vision auto-
  // pause alert. Hits the printer resume endpoint AND marks the alert
  // read in one click. Surfaced when the alert_type is a vision
  // detection class and the alert references a printer.
  const handleResumeFromAlert = async (alert) => {
    if (!alert.printer_id) return
    setActionLoading(alert.id)
    try {
      const receipt = await fetchAPI<ControlReceipt>(`/printers/${alert.printer_id}/resume`, { method: 'POST' })
      if (!receipt?.success) {
        toast.error(t('alerts.resume_check'))
        return
      }
      await handleMarkRead(alert.id)
      toast.success(receipt?.message || t('alerts.requested'))
      void controlPrinters.refetch()
    } catch (err: any) {
      toast.error(t('alerts.failed', { error: err?.message || t('common.unknown_error') }))
    } finally {
      setActionLoading(null)
    }
  }



  const handleMarkAllRead = async () => {
    try {
      await alertsApi.markAllRead()
      window.dispatchEvent(new Event('odin:alerts-changed'))
      if (!reloadOnChange) setAlerts(prev => prev.map(a => ({ ...a, is_read: true })))
    } catch (err: any) {
      toast.error(t('alerts.all_failed'))
    }
  }

  const getActionLink = (alert) => {
    if (alert.metadata_json?.kind === 'disk_space_low') return { label: t('alerts.timelapses'), path: '/timelapses' }
    if (BACKUP_SETTINGS_KINDS.has(alert.metadata_json?.kind)) {
      return { label: t('alerts.backups'), path: '/settings?tab=system#backups' }
    }
    if (alert.metadata_json?.restart_question_id && alert.printer_id) return { label: t('alerts.confirm'), path: `/printers/${alert.printer_id}#dispatch-recovery` }
    if (alert.job_id) return { label: t('alerts.job'), path: '/jobs' }
    if (alert.metadata_json?.kind === 'demand_short') return { label: t('alerts.demand'), path: '/spools?view=demand' }
    if (alert.spool_id) return { label: t('alerts.spool'), path: '/spools' }
    if (alert.printer_id) return { label: t('alerts.printer'), path: '/printers' }
    if (alert.alert_type === 'maintenance_overdue') return { label: t('alerts.maintenance'), path: '/maintenance' }
    return null
  }

  const handleApproveFromAlert = async (alert) => {
    if (!alert.job_id) return
    setActionLoading(alert.id)
    try {
      await approveJob(alert.job_id)
      await handleMarkRead(alert.id)
      loadAlerts()
    } catch (err: any) {
      console.error('Failed to approve job:', err)
    } finally {
      setActionLoading(null)
    }
  }

  const handleRejectFromAlert = async (alert) => {
    if (!rejectReason.trim()) return
    setActionLoading(alert.id)
    try {
      await rejectJob(alert.job_id, rejectReason)
      await handleMarkRead(alert.id)
      setRejectingAlertJobId(null)
      setRejectReason('')
      loadAlerts()
    } catch (err: any) {
      console.error('Failed to reject job:', err)
    } finally {
      setActionLoading(null)
    }
  }

  // Group-level actions: sequential, per-alert API calls. Only members whose call
  // succeeded change state, so failed members stay visible; a partial failure is
  // reported with the page's toast pattern.
  const [groupBusy, setGroupBusy] = useState(false)
  const groupBusyRef = useRef(false)
  const runGroupAction = async (
    ids: number[],
    call: (id: number) => Promise<unknown>,
    action: 'read' | 'dismiss',
    onDone: (done: number[]) => void,
  ) => {
    if (groupBusyRef.current) return
    groupBusyRef.current = true
    setGroupBusy(true)
    try {
      const done: number[] = []
      for (const id of ids) {
        try {
          await call(id)
          done.push(id)
        } catch { /* counted below */ }
      }
      if (done.length > 0) onDone(done)
      if (done.length < ids.length) {
        const counts = { count: ids.length, failed: ids.length - done.length }
        toast.error(action === 'read' ? t('alerts.group_read_failed', counts) : t('alerts.group_dismiss_failed', counts))
      }
    } finally {
      groupBusyRef.current = false
      setGroupBusy(false)
    }
  }

  // After a group action the list is read again from the start, under whatever filter is on
  // screen by then. Patching the loaded rows and the paging offset by hand went wrong whenever
  // the filter changed mid-action, or when marking read removed rows from the Unread list.
  const afterGroup = useRef<() => void>(() => {})
  afterGroup.current = () => {
    if (!reloadOnChange) void loadAlerts(true)
    window.dispatchEvent(new Event('odin:alerts-changed'))
  }

  const handleGroupMarkRead = (ids: number[]) =>
    runGroupAction(ids, id => alertsApi.markRead(id), 'read', () => afterGroup.current())

  const handleGroupDismiss = (ids: number[]) =>
    runGroupAction(ids, id => alertsApi.dismiss(id), 'dismiss', () => afterGroup.current())

  // Per-alert action buttons, shared by single rows and group members.
  const renderActions = (alert) => (
    <div className="flex flex-wrap items-center gap-1 shrink-0 max-w-full">
      {alert.alert_type === 'job_submitted' && !alert.is_read && alert.job_id && (
        <>
          <button
            onClick={() => handleApproveFromAlert(alert)}
            disabled={actionLoading === alert.id}
            className="p-1.5 rounded-md transition-colors hover:bg-green-900/50 text-green-400"
            title={t('alerts.approve')}
          >
            <CheckCircle size={14} />
          </button>
          <button
            onClick={() => setRejectingAlertJobId(rejectingAlertJobId === alert.id ? null : alert.id)}
            disabled={actionLoading === alert.id}
            className="p-1.5 rounded-md transition-colors hover:bg-red-900/50 text-red-400"
            title={t('alerts.reject')}
          >
            <XCircle size={14} />
          </button>
        </>
      )}
      {getActionLink(alert) && alert.alert_type !== 'job_submitted' && (
        <a
          href={getActionLink(alert).path}
          className="p-1.5 rounded-md transition-colors hover:bg-[var(--brand-input-bg)] text-[var(--brand-text-muted)]"
          title={getActionLink(alert).label}
        >
          <ExternalLink size={14} />
        </a>
      )}
      {/* v1.8.8: one-click "false alarm — resume" on
          vision auto-pause alerts. */}
      {VISION_ALERT_TYPES.has(alert.alert_type) && pendingMessage(printerFor(alert), t) && <span>{pendingMessage(printerFor(alert), t)}</span>}
      {VISION_ALERT_TYPES.has(alert.alert_type) && !alert.is_read && alert.printer_id && (
        printerFor(alert)?.unavailable_controls?.includes('resume') ? <span>{unavailableMessage('resume', t)}</span> :
        <button
          onClick={() => handleResumeFromAlert(alert)}
          disabled={actionLoading === alert.id || activeControl(printerFor(alert))?.action === 'resume'}
          className="p-1.5 rounded-md transition-colors hover:bg-green-900/40 text-green-400"
          title={t('alerts.resume', { action: controlLabel(printerFor(alert), 'resume', t) })}
        >
          <CheckCircle size={14} />
        </button>
      )}
      {!alert.is_read && (
        <button
          onClick={() => handleMarkRead(alert.id)}
          className="p-1.5 rounded-md transition-colors hover:bg-[var(--brand-input-bg)] text-[var(--brand-text-muted)]"
          title={t('alerts.read')}
        >
          <Check size={14} />
        </button>
      )}
      {canDelete && (
        <button
          onClick={() => handleDelete(alert.id)}
          disabled={deletingIds.has(alert.id)}
          aria-label={t('alerts.delete')}
          title={t('alerts.delete')}
          className="p-1.5 rounded-md transition-colors hover:bg-red-900/50 text-[var(--brand-text-muted)] hover:text-red-400 disabled:opacity-50"
        >
          <Trash2 size={14} />
        </button>
      )}
      {!alert.is_dismissed && (
        <button
          onClick={() => handleDismiss(alert.id)}
          className="p-1.5 rounded-md transition-colors hover:bg-red-900/50 text-[var(--brand-text-muted)] hover:text-red-400"
          title={t('alerts.dismiss')}
        >
          <X size={14} />
        </button>
      )}
    </div>
  )

  const renderRejectForm = (alert) => rejectingAlertJobId === alert.id && (
    <div className="mt-3 pt-3 px-4 pb-4 border-t border-[var(--brand-card-border)]">
      <label className="block text-xs text-[var(--brand-text-muted)] mb-1">{t('alerts.reason')}</label>
      <div className="flex flex-wrap gap-2">
        <input
          type="text"
          value={rejectReason}
          onChange={(e) => setRejectReason(e.target.value)}
          placeholder={t('alerts.example')}
          className="flex-1 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-2 py-1.5 text-sm text-white"
          autoFocus
          onKeyDown={(e) => e.key === 'Enter' && rejectReason.trim() && handleRejectFromAlert(alert)}
        />
        <Button
          variant="danger"
          size="sm"
          onClick={() => handleRejectFromAlert(alert)}
          disabled={!rejectReason.trim() || actionLoading === alert.id}
        >
          {t('outcome.reject')}
        </Button>
        <Button
          variant="tertiary"
          size="sm"
          onClick={() => { setRejectingAlertJobId(null); setRejectReason('') }}
        >
          {t('common.cancel')}
        </Button>
      </div>
    </div>
  )

  const unreadCount = useUnreadAlerts()

  return (
    <div className="p-4 md:p-6 max-w-4xl mx-auto [overflow-wrap:anywhere]">
      <PageHeader
        icon={Bell}
        helpLabel={t('alerts.config')}
        title={t('alerts.title')}
        subtitle={unreadCount > 0 ? t('alerts.unread_count', { count: unreadCount }) : undefined}
      >
        {unreadCount > 0 && (
          <Button size="sm" onClick={handleMarkAllRead}>
            {t('alerts.read_all')}
          </Button>
        )}
      </PageHeader>

      <DigestStatusStrip />
      {dashboard && <p className="mb-3 text-sm">{t('dashboard.alerts')}{activeTab === 'current' && <> · {t('alerts.current')}</>}</p>}

      <label className="mb-3 flex flex-wrap items-center gap-2">{t('alerts.type')}
        <select value={alertType || ''} onChange={event => updateSearchParams({ alert_type: event.target.value })}
          className="min-h-11 max-w-full rounded-md border bg-[var(--brand-surface)] px-2">
          <option value="">{t('alerts.types')}</option>
          {Object.entries(typeLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
      </label>
      <ScrollTabs className="flex gap-1 mb-6 p-1 rounded-md max-sm:overflow-x-auto" style={{ backgroundColor: 'var(--brand-sidebar-bg)' }} fadeClassName="from-[var(--brand-sidebar-bg)]">
        {tabs.map(tab => (
          <button
            key={tab.key}
            onClick={() => handleTabChange(tab.key)}
            data-scrolltab-active={activeTab === tab.key ? 'true' : undefined}
            className="px-3 py-1.5 text-xs font-medium rounded-md transition-colors"
            style={activeTab === tab.key
              ? { backgroundColor: 'var(--brand-accent)', color: foundry ? 'var(--brand-on-primary)' : 'white' }
              : { color: 'var(--brand-text-muted)' }
            }
          >
            {tab.label}
          </button>
        ))}
      </ScrollTabs>

      <div className="space-y-3">
        {loading && alerts.length === 0 ? (
          <PageState kind="loading" className="text-center py-12" style={{ color: 'var(--brand-text-muted)' }}>{t('alerts.loading')}</PageState>
        ) : alerts.length === 0 ? (
          <EmptyState
            icon={Bell}
            title={t('alerts.empty')}
          />
        ) : (
          // Grouping runs on the rows loaded so far only (this page paginates with
          // "Load more"); repeats that sit on a page not yet loaded are not merged.
          groupAlerts(alerts).map(group => {
            if (group.alerts.length > 1) {
              const groupSev = SEVERITY_STYLES[group.newest.severity] || SEVERITY_STYLES.info
              const GroupIcon = alertTypeIcons[group.newest.alert_type] || SEVERITY_ICONS[group.newest.severity] || Info
              return (
                <AlertGroupRow
                  key={group.newest.id}
                  group={group}
                  icon={<GroupIcon size={18} className={`shrink-0 ${SEVERITY_ICON_COLORS[group.newest.severity] || 'text-green-500'}`} />}
                  borderClass={groupSev.bg}
                  busy={groupBusy}
                  onMarkRead={handleGroupMarkRead}
                  onDismiss={handleGroupDismiss}
                  renderActions={renderActions}
                  renderExtra={renderRejectForm}
                />
              )
            }
            const alert = group.alerts[0]
            const sev = SEVERITY_STYLES[alert.severity] || SEVERITY_STYLES.info

            return (
              <div
                key={alert.id}
                className={`rounded-md border border-l-4 ${sev.bg} transition-all ${!alert.is_read ? 'ring-1 ring-[var(--brand-primary)]/20' : ''}`}
                style={{
                  backgroundColor: 'var(--brand-card-bg)',
                  borderColor: 'var(--brand-sidebar-border)',
                  opacity: alert.is_read ? 0.7 : 1,
                }}
              >
                <div className="p-4">
                  <div className="flex flex-col sm:flex-row items-start justify-between gap-3">
                    <div className="flex gap-3 min-w-0 max-w-full flex-1">
                      {(() => { const SevIcon = alertTypeIcons[alert.alert_type] || SEVERITY_ICONS[alert.severity] || Info; return <SevIcon size={18} className={`shrink-0 ${SEVERITY_ICON_COLORS[alert.severity] || 'text-green-500'}`} /> })()}
                      <div className="min-w-0 flex-1">
                        <AlertTitle title={alertTitle(alert, t)} />
                        <AlertCondition active={alert.condition_active} />
                        {alert.metadata_json?.summary && <CompletionSummary summary={alert.metadata_json.summary} />}
                        {alert.message && (
                          <p className="text-xs mt-1 leading-relaxed [overflow-wrap:anywhere]" style={{ color: 'var(--brand-text-secondary)' }}>
                            {alertMessage(alert, t)}
                          </p>
                        )}
                        <div className="flex flex-wrap items-center gap-3 mt-2">
                          <span className="text-[10px]" style={{ color: 'var(--brand-text-muted)' }}>
                            {formatDate(alert.created_at, formatLocale)}
                          </span>
                          {alert.printer_name && (
                            <span className="text-[10px] px-1.5 py-0.5 rounded-md" style={{
                              backgroundColor: 'var(--brand-sidebar-bg)',
                              color: 'var(--brand-text-muted)',
                            }}>
                              {alert.printer_name}
                            </span>
                          )}
                        </div>
                      </div>
                    </div>

                    {renderActions(alert)}
                  </div>
                </div>
                  {renderRejectForm(alert)}
              </div>
            )
          })
        )}
      </div>

      {hasMore && (
        <div className="text-center mt-6">
          <Button
            variant="secondary"
            onClick={() => loadAlerts(false)}
            loading={loading}
          >
            {t('alerts.more')}
          </Button>
        </div>
      )}
    </div>
  )
}
