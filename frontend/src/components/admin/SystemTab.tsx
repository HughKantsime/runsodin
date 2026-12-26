import type { StatsData } from '../../api/reporting'
import { useTranslation } from '../../contexts/I18nContext'
import SliceFactsBackfill from './SliceFactsBackfill'
import UpdateSettings from './UpdateSettings'
import PageState from '../ui/PageState'
import { useState, useEffect, useRef } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { Database, HardDrive, Plus, RefreshCw, Download, Trash2, CheckCircle, AlertTriangle, FileSpreadsheet, FileText, Shield, Wifi, Save, Smartphone } from 'lucide-react'
import { gdpr, fetchAPI, config as configApi, backups as backupsApi, downloadBlob, adminBundle } from '../../api'
import BackupRestore from './BackupRestore'
import TroubleshootingPanel from './TroubleshootingPanel'
import DataRetentionSettings from './DataRetentionSettings'
import TimelapseFrames from './TimelapseFrames'
import LibraryFolders from './LibraryFolders'
import TimelapseArchive from './TimelapseArchive'
import ReportScheduleManager from './ReportScheduleManager'
import ChargebackReport from './ChargebackReport'
import { useLicense } from '../../LicenseContext'
import toast from 'react-hot-toast'
import { Button, Card, Input } from '../ui'
import { clearSensitiveBrowserState } from '../../permissions'
import { parseServerDate } from '../../utils/shared'

function downloadExport(endpoint, filename) {
  // endpoint comes in as '/api/...' — strip the /api prefix for downloadBlob
  const path = endpoint.startsWith('/api') ? endpoint.slice(4) : endpoint
  downloadBlob(path, filename).catch(() => {})
}

function NetworkTab() {
  const { t } = useTranslation()
  const [hostIp, setHostIp] = useState('')
  const [detectedIp, setDetectedIp] = useState('')
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    configApi.getNetwork()
      .then(data => {
        setDetectedIp(data.detected_ip || '')
        // Show configured IP if available, otherwise show detected
        const configuredRow = data.configured_ip
        if (configuredRow) setHostIp(configuredRow)
        else if (data.detected_ip) setHostIp(data.detected_ip)
      })
      .catch(() => {})
    // Also fetch from system_config
    fetchAPI('/admin/oidc').catch(() => {})
  }, [])


  const handleSave = async () => {
    setError('')
    setSaving(true)
    setSaved(false)
    try {
      await configApi.saveNetwork({ host_ip: hostIp })
      setSaved(true)
      setTimeout(() => setSaved(false), 3000)
    } catch (err) {
      setError(err.message)
    } finally {
      setSaving(false)
    }
  }

  return (
    <Card padding="lg" className="mb-4 md:mb-6">
      <div className="flex items-center gap-2 md:gap-3 mb-4">
        <Wifi size={18} className="text-[var(--brand-primary)]" />
        <h2 className="text-lg md:text-xl font-display font-semibold">{t('general.network_camera_streaming')}</h2>
      </div>
      <p className="text-[var(--brand-text-muted)] text-sm mb-4">
        {t('general.configure_the_host_ip_address_for_webrtc')}
      </p>
      <div className="space-y-4">
        <div>
          <label className="block text-sm font-medium text-[var(--brand-text-secondary)] mb-1.5">{t('general.host_ip_address')}</label>
          <div className="flex gap-2">
            <Input aria-label={t('general.host_ip_input')}
              type="text"
              value={hostIp}
              onChange={e => { setHostIp(e.target.value); setSaved(false) }}
              placeholder={t('general.e_g_192_168_1_100')}
              className="flex-1"
            />
            <Button
              variant="primary"
              icon={Save}
              loading={saving}
              disabled={!hostIp}
              onClick={handleSave}
            >
              {saved ? t('general.saved') : t('common.save')}
            </Button>
          </div>
          {detectedIp && <p className="text-xs text-[var(--brand-text-muted)] mt-1">{t('system.auto_detected_ip', { ip: detectedIp })} {detectedIp.startsWith('172.') && t('system.docker_internal_use_your_host_lan_ip')}</p>}
        </div>
        {error && (
          <div className="p-3 bg-red-900/30 border border-red-700/50 rounded-md text-sm text-red-300">
            {error}
          </div>
        )}
        <p className="text-xs text-[var(--brand-text-muted)]">
          {t('general.without_this_setting_camera_streams_may_show')}
        </p>
      </div>
    </Card>
  )
}

function PrivacyDataCard() {
  const { t } = useTranslation()
  const [exporting, setExporting] = useState(false)
  const [erasing, setErasing] = useState(false)
  const [confirmErase, setConfirmErase] = useState(false)
  const [message, setMessage] = useState(null)
  const eraseButtonRef = useRef<HTMLButtonElement | null>(null)
  const confirmEraseRef = useRef<HTMLButtonElement | null>(null)
  const confirmationWasOpenRef = useRef(false)

  useEffect(() => {
    if (confirmErase) {
      confirmationWasOpenRef.current = true
      confirmEraseRef.current?.focus()
    } else if (confirmationWasOpenRef.current) {
      confirmationWasOpenRef.current = false
      eraseButtonRef.current?.focus()
    }
  }, [confirmErase])

  const getCurrentUserId = async () => {
    try {
      const me = await fetchAPI<{ id?: number }>('/auth/me')
      return me?.id || null
    } catch {
      return null
    }
  }

  const handleExport = async () => {
    setExporting(true)
    setMessage(null)
    try {
      const userId = await getCurrentUserId()
      if (!userId) {
        setMessage({ type: 'error', text: t('system.could_not_determine_user_id') })
        return
      }
      const data = await gdpr.exportData(userId)
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' })
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `odin-my-data-${new Date().toISOString().slice(0, 10)}.json`
      document.body.appendChild(a)
      a.click()
      document.body.removeChild(a)
      URL.revokeObjectURL(url)
      setMessage({ type: 'success', text: t('system.data_exported_successfully') })
    } catch (err) {
      setMessage({ type: 'error', text: err.message || t('stock.export_failed') })
    } finally {
      setExporting(false)
    }
  }

  const handleErase = async () => {
    setErasing(true)
    setMessage(null)
    try {
      const userId = await getCurrentUserId()
      if (!userId) {
        setMessage({ type: 'error', text: t('system.could_not_determine_user_id') })
        return
      }
      await gdpr.eraseData(userId)
      // Clear session — call logout to clear cookie
      await fetch('/api/auth/logout', { method: 'POST', credentials: 'include' }).catch(() => {})
      await clearSensitiveBrowserState()
      window.location.href = '/login'
    } catch (err) {
      setMessage({ type: 'error', text: err.message || t('system.erase_failed') })
    } finally {
      setErasing(false)
      setConfirmErase(false)
    }
  }

  return (
    <Card padding="lg" className="mb-4 md:mb-6">
      <div className="flex items-center gap-2 md:gap-3 mb-4">
        <Shield size={18} className="text-[var(--brand-primary)]" />
        <h2 className="text-lg md:text-xl font-display font-semibold">{t('system.privacy_data')}</h2>
      </div>
      <p className="text-sm text-[var(--brand-text-secondary)] mb-4">
        {t('system.export_or_erase_your_personal_data_in')}
      </p>
      <div className="flex flex-wrap gap-3">
        <Button variant="primary" icon={Download} loading={exporting} onClick={handleExport}>
          {t('system.export_my_data')}
        </Button>
        {confirmErase ? (
          <div
            className="flex items-center gap-2"
            role="alertdialog"
            aria-modal="false"
            aria-labelledby="erase-confirmation-title"
            onKeyDown={(event) => {
              if (event.key === 'Escape') setConfirmErase(false)
            }}
          >
            <span id="erase-confirmation-title" className="sr-only">{t('system.confirm_permanent_erasure_of_your_odin_account')}</span>
            <Button ref={confirmEraseRef} variant="danger" icon={Trash2} loading={erasing} onClick={handleErase}>
              {t('system.confirm_erase')}
            </Button>
            <Button variant="tertiary" onClick={() => setConfirmErase(false)}>
              {t('common.cancel')}
            </Button>
          </div>
        ) : (
          <Button ref={eraseButtonRef} variant="danger" icon={Trash2} onClick={() => setConfirmErase(true)} className="bg-red-900/50 hover:bg-red-800/50 text-red-300 border border-red-700/50">
            {t('system.erase_my_data')}
          </Button>
        )}
      </div>
      {message && (
        <div className={`mt-3 text-sm px-3 py-2 rounded-md ${message.type === 'success' ? 'bg-green-900/30 text-green-400' : 'bg-red-900/30 text-red-400'}`}>
          {message.text}
        </div>
      )}
      <p className="text-xs text-[var(--brand-text-muted)] mt-3">
        {t('system.erasing_your_data_is_permanent_your_account')}
      </p>
    </Card>
  )
}

function InstallAppCard() {
  const { t } = useTranslation()
  const [deferredPrompt, setDeferredPrompt] = useState(null)
  const [installed, setInstalled] = useState(false)

  useEffect(() => {
    const handler = (e) => { e.preventDefault(); setDeferredPrompt(e) }
    window.addEventListener('beforeinstallprompt', handler)
    window.addEventListener('appinstalled', () => setInstalled(true))
    // Check if already installed (standalone mode)
    if (window.matchMedia('(display-mode: standalone)').matches) setInstalled(true)
    return () => window.removeEventListener('beforeinstallprompt', handler)
  }, [])

  if (installed) {
    return (
      <div className="flex items-center gap-2 bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4 md:p-6 mb-4 md:mb-6">
        <Smartphone size={18} className="text-green-400" />
        <span className="font-display font-semibold">{t('system.app_installed')}</span>
        <span className="text-[var(--brand-text-muted)] text-sm ml-auto">{t('system.running_as_standalone_app')}</span>
      </div>
    )
  }

  if (!deferredPrompt) return null

  return (
    <div className="flex items-center gap-2 bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4 md:p-6 mb-4 md:mb-6">
      <Smartphone size={18} className="text-[var(--brand-primary)]" />
      <div>
        <span className="font-display font-semibold">{t('system.install_app')}</span>
        <p className="text-[var(--brand-text-muted)] text-sm">{t('system.add_o_d_i_n_to_your')}</p>
      </div>
      <Button
        variant="primary"
        onClick={() => { deferredPrompt.prompt(); deferredPrompt.userChoice.then(() => setDeferredPrompt(null)) }}
        className="ml-auto"
      >
        {t('system.install')}
      </Button>
    </div>
  )
}

/** Which ODIN this is. It used to sit in the sidebar footer. */
function AboutVersion() {
  const { t } = useTranslation()
  return (
    <p className="text-xs text-[var(--brand-text-muted)] mb-4 md:mb-6" data-testid="about-version">
      {t('system.o_d_i_n_version_version', { version: typeof __APP_VERSION__ === 'string' ? __APP_VERSION__ : t('slot.unknown') })}
    </p>
  )
}

function AuditLogLink() {
  const { t } = useTranslation()
  return (
    <a href="/audit" className="flex items-center gap-2 bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4 md:p-6 mb-4 md:mb-6 hover:bg-[var(--brand-input-bg)]/50 transition-colors">
      <FileText size={18} className="text-[var(--brand-primary)]" />
      <span className="font-display font-semibold">{t('auditLogs.audit_log')}</span>
      <span className="text-[var(--brand-text-muted)] text-sm ml-auto">{t('system.view_full_audit_log')}</span>
    </a>
  )
}

export default function SystemTab() {
  const { t, formatLocale } = useTranslation()
  const analyticsLicensed = useLicense().hasFeature('analytics')
  const [bundlePending, setBundlePending] = useState(false)
  const [bundleError, setBundleError] = useState('')
  const bundleInFlight = useRef(false)
  const downloadSupportBundle = async () => {
    if (bundleInFlight.current) return
    bundleInFlight.current = true
    setBundlePending(true)
    setBundleError('')
    try {
      await adminBundle.download(t)
    } catch (err) {
      setBundleError(err instanceof Error ? err.message : t('system.could_not_download_support_bundle_please_try'))
    } finally {
      bundleInFlight.current = false
      setBundlePending(false)
    }
  }
  const queryClient = useQueryClient()
  const [deleteConfirm, setDeleteConfirm] = useState(null)
  useEffect(() => {
    // Deep link from the system-notice banner: /settings?tab=system#backups
    if (window.location.hash === '#backups') document.getElementById('backups')?.scrollIntoView?.()
  }, [])

  // D89: jobs.completed is not sent by the server, see report.
  type SystemStats = StatsData & { jobs: { completed?: number } }
  const { data: statsData } = useQuery({ queryKey: ['stats'], queryFn: () => fetchAPI<SystemStats>('/stats') })
  const { data: backups, isLoading: backupsLoading } = useQuery({
    queryKey: ['backups'],
    queryFn: backupsApi.list
  })

  const formatSize = (bytes) => {
    if (bytes < 1024) return `${bytes} B`
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
    return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
  }

  const formatDate = (dateStr) => {
    const d = parseServerDate(dateStr)
    return d.toLocaleDateString(formatLocale ?? 'en-US', {
      month: 'short', day: 'numeric', year: 'numeric',
      hour: '2-digit', minute: '2-digit'
    })
  }

  const createBackup = useMutation({
    mutationFn: backupsApi.create,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['backups'] })
      toast.success(t('system.backup_created'))
    },
    onError: (err: any) => toast.error(t('system.backup_failed_message', { message: err?.message || t('common.unknown_error') })),
  })

  const stageBackup = useMutation({
    mutationFn: (filename: string) => backupsApi.stage(filename, t),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['backups'] })
      queryClient.invalidateQueries({ queryKey: ['system-notices'] })
      toast.success(t('system.restore_validated_and_staged_restart_odin_to'))
    },
    onError: (err: any) => toast.error(t('system.stage_restore_failed_message', { message: err?.message || t('common.unknown_error') })),
  })

  const deleteBackup = useMutation({
    mutationFn: backupsApi.remove,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['backups'] })
      queryClient.invalidateQueries({ queryKey: ['system-notices'] })
      setDeleteConfirm(null)
    },
    onError: (err: any) => toast.error(t('system.delete_backup_failed_message', { message: err?.message || t('common.unknown_error') })),
  })

  return (
    <div className="max-w-4xl">
      {/* Database Info */}
      <Card padding="lg" className="mb-4 md:mb-6">
        <div className="flex items-center gap-2 md:gap-3 mb-4">
          <Database size={18} className="text-[var(--brand-primary)]" />
          <h2 className="text-lg md:text-xl font-display font-semibold">{t('system.database')}</h2>
        </div>
        <div className="grid grid-cols-2 md:grid-cols-4 gap-3 md:gap-4">
          <div className="bg-[var(--brand-input-bg)] rounded-md p-3 md:p-4">
            <div className="text-xl md:text-2xl font-bold">{statsData?.printers?.total || 0}</div>
            <div className="text-xs md:text-sm text-[var(--brand-text-secondary)]">{t('nav.printers')}</div>
          </div>
          <div className="bg-[var(--brand-input-bg)] rounded-md p-3 md:p-4">
            <div className="text-xl md:text-2xl font-bold">{statsData?.models || 0}</div>
            <div className="text-xs md:text-sm text-[var(--brand-text-secondary)]">{t('nav.models')}</div>
          </div>
          <div className="bg-[var(--brand-input-bg)] rounded-md p-3 md:p-4">
            <div className="text-xl md:text-2xl font-bold">{(statsData?.jobs?.pending || 0) + (statsData?.jobs?.scheduled || 0) + (statsData?.jobs?.printing || 0)}</div>
            <div className="text-xs md:text-sm text-[var(--brand-text-secondary)]">{t('system.active_jobs')}</div>
          </div>
          <div className="bg-[var(--brand-input-bg)] rounded-md p-3 md:p-4">
            <div className="text-xl md:text-2xl font-bold">{statsData?.jobs?.completed || 0}</div>
            <div className="text-xs md:text-sm text-[var(--brand-text-secondary)]">{t('jobs.completed')}</div>
          </div>
        </div>
      </Card>

      <TroubleshootingPanel />

      <Card padding="lg" className="mb-4 md:mb-6">
        <h2 className="text-lg font-display font-semibold mb-2">{t('system.support_bundle')}</h2>
        <p className="text-sm text-[var(--brand-text-muted)] mb-3">{t('system.download_diagnostic_information_and_redacted_logs_to')}</p>
        <Button variant="secondary" icon={Download} disabled={bundlePending} onClick={downloadSupportBundle}>
          {bundlePending ? t('system.preparing_support_bundle') : t('system.download_support_bundle')}
        </Button>
        {bundleError && <p role="alert" className="text-sm text-red-400 mt-2">{bundleError}</p>}
      </Card>

      {/* Database Backups */}
      <Card padding="lg" className="mb-4 md:mb-6" id="backups">
        <div className="flex items-center justify-between mb-4 flex-wrap gap-3">
          <div className="flex items-center gap-2 md:gap-3">
            <HardDrive size={18} className="text-[var(--brand-primary)]" />
            <h2 className="text-lg md:text-xl font-display font-semibold">{t('alerts.backups')}</h2>
          </div>
          <Button variant="primary" icon={Plus} loading={createBackup.isPending} onClick={() => createBackup.mutate()}>
            {t('system.create_backup')}
          </Button>
        </div>

        {createBackup.isSuccess && (
          <div className="mb-4 p-3 bg-green-500/10 border border-green-500/30 rounded-md flex items-center gap-2">
            <CheckCircle size={16} className="text-green-400 shrink-0" />
            <span className="text-green-200 text-sm">
              {t('system.backup_created_file_size', { file: createBackup.data?.filename ?? '', size: formatSize(createBackup.data?.size_bytes || 0) })}
            </span>
          </div>
        )}

        {createBackup.isError && (
          <div className="mb-4 p-3 bg-red-500/10 border border-red-500/30 rounded-md flex items-center gap-2">
            <AlertTriangle size={16} className="text-red-400 shrink-0" />
            <span className="text-red-200 text-sm">{t('system.failed_to_create_backup')}</span>
          </div>
        )}

        {backupsLoading && (
          <PageState kind="loading" className="text-center text-[var(--brand-text-secondary)] py-6 text-sm">{t('system.loading_backups')}</PageState>
        )}

        {!backupsLoading && (!backups || backups.length === 0) && (
          <PageState kind="empty" className="text-center text-[var(--brand-text-muted)] py-6 text-sm">
            {t('system.no_backups_yet_create_your_first_backup')}
          </PageState>
        )}

        {!backupsLoading && backups && backups.length > 0 && (
          <div className="space-y-2">
            {backups.map((backup) => (
              <div
                key={backup.filename}
                className={t.locale === 'en' ? 'flex items-center justify-between p-3 bg-[var(--brand-input-bg)] rounded-md gap-3' : 'flex flex-wrap items-center justify-between p-3 bg-[var(--brand-input-bg)] rounded-md gap-3'}
              >
                <div className={t.locale === 'en' ? 'min-w-0 flex-1' : 'min-w-0 flex-1 basis-40'}>
                  <div className="text-sm text-[var(--brand-text-primary)] font-mono truncate">{backup.filename}</div>
                  <div className="text-xs text-[var(--brand-text-secondary)] mt-0.5">
                    {formatSize(backup.size_bytes)} · {formatDate(backup.created_at)}
                  </div>
                  {backup.quarantined && (
                    <PageState kind="error" role="alert" className="mt-1 text-xs text-amber-300">
                      <span className="font-medium">{t('system.restore_not_applied_database_unchanged')}</span> {backup.reason} {backup.action}
                    </PageState>
                  )}
                </div>
                <div className={t.locale === 'en' ? 'flex items-center gap-2 shrink-0' : 'flex flex-wrap items-center gap-2 shrink-0 max-w-full'}>
                  {backup.quarantined && (
                    <Button variant="secondary" size="sm" loading={stageBackup.isPending} onClick={() => stageBackup.mutate(backup.filename)}>
                      {t('system.stage_again')}
                    </Button>
                  )}
                  <Button
                    variant="tertiary"
                    size="icon"
                    icon={Download}
                    onClick={() => backupsApi.download(backup.filename, false, t)}
                    title={t('system.download_backup')}
                  />
                  {backup.audit_keys && <Button variant="secondary" size="sm"
                    onClick={() => backupsApi.download(backup.filename, true, t)}>
                    {t('system.download_with_audit_keys')}
                  </Button>}
                  {deleteConfirm === backup.filename ? (
                    <div className="flex items-center gap-1">
                      <Button variant="danger" size="sm" loading={deleteBackup.isPending} onClick={() => deleteBackup.mutate(backup.filename)}>
                        {t('common.confirm')}
                      </Button>
                      <Button variant="tertiary" size="sm" onClick={() => setDeleteConfirm(null)}>
                        {t('common.cancel')}
                      </Button>
                    </div>
                  ) : (
                    <Button
                      variant="tertiary"
                      size="icon"
                      icon={Trash2}
                      onClick={() => setDeleteConfirm(backup.filename)}
                      title={t('system.delete_backup')}
                      className="hover:bg-red-900 hover:text-red-400"
                    />
                  )}
                </div>
              </div>
            ))}
          </div>
        )}

        <p className="text-xs text-[var(--brand-text-muted)] mt-3">
          {t('system.backups_use_sqlite_s_online_backup_api')}
        </p>
        <div className="border-t border-[var(--brand-card-border)] mt-4 pt-4">
          <BackupRestore />
        </div>
      </Card>

      {/* Data Export */}
      <Card padding="lg" className="mb-4 md:mb-6">
        <div className="flex items-center gap-2 md:gap-3 mb-4">
          <FileSpreadsheet size={18} className="text-[var(--brand-primary)]" />
          <h2 className="text-lg md:text-xl font-display font-semibold">{t('system.data_export')}</h2>
        </div>
        <p className="text-sm text-[var(--brand-text-secondary)] mb-4">
          {t('system.export_your_data_as_csv_files_for')}
        </p>
        <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
          <Button variant="secondary" icon={Download} onClick={() => downloadExport('/api/export/jobs', 'jobs_export.csv')} fullWidth className="py-3">
            {t('nav.jobs')}
          </Button>
          <Button variant="secondary" icon={Download} onClick={() => downloadExport('/api/export/models', 'models_export.csv')} fullWidth className="py-3">
            {t('nav.models')}
          </Button>
          <Button variant="secondary" icon={Download} onClick={() => downloadExport('/api/export/spools', 'spools_export.csv')} fullWidth className="py-3">
            {t('nav.spools')}
          </Button>
          <Button variant="secondary" icon={Download} onClick={() => downloadExport('/api/export/filament-usage', 'filament_usage_export.csv')} fullWidth className="py-3">
            {t('system.filament_usage')}
          </Button>
        </div>
      </Card>
      <TimelapseFrames />
      <TimelapseArchive />
      <LibraryFolders />
      {/* Data Retention */}
      <Card padding="lg" className="mb-4 md:mb-6">
        <DataRetentionSettings />
      </Card>

      {/* Scheduled Reports */}
      <Card padding="lg" className="mb-4 md:mb-6">
        <ReportScheduleManager />
      </Card>

      {/* Cost Chargebacks (Pro analytics; backend 403 below Pro) */}
      {analyticsLicensed && <Card padding="lg" className="mb-4 md:mb-6">
        <ChargebackReport />
      </Card>}

      <InstallAppCard />
      <AuditLogLink />
      <UpdateSettings />
      <SliceFactsBackfill />
      <AboutVersion />

      {/* Privacy & Data (GDPR) */}
      <PrivacyDataCard />
    </div>
  )
}
