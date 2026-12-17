import { useTranslation } from '../../contexts/I18nContext'
import { useQuery } from '@tanstack/react-query'
import { AlertCircle, CheckCircle2, DatabaseBackup, KeyRound, Link2, Printer, School, UsersRound } from 'lucide-react'
import { education } from '../../api'
import { Card, EmptyState } from '../ui'

export default function ReadinessPanel({ orgId }: { orgId?: number | null }) {
  const { t, formatLocale } = useTranslation()
  const query = useQuery({ queryKey: ['education-readiness', orgId], queryFn: () => education.readiness(orgId) })
  if (query.isLoading) return <p className="text-sm text-[var(--brand-text-secondary)]">{t('edu.checking_poc_readiness')}</p>
  if (!query.data || query.isError) {
    return <EmptyState icon={AlertCircle} title={t('edu.readiness_unavailable')} description={t('edu.odin_could_not_load_the_tenant_readiness')} />
  }
  const value = query.data
  const storage = value.storage
  const gib = (bytes: number | null) => {
    if (bytes == null) return t('common.unknown')
    const size = bytes / 1024 ** 3
    return formatLocale ? size.toLocaleString(formatLocale, { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : size.toFixed(2)
  }
  const storageDetail = storage?.status === 'configuration_error'
    ? t('edu.upload_storage_configuration_is_invalid_ask_your')
    : !storage || storage.status === 'unknown'
    ? t('edu.storage_could_not_be_measured_ask_your')
    : storage.status !== 'ready' && storage.status !== 'blocked'
    ? storage.status
    : [
        storage.administrator_override ? t('edu.minimum', { size: gib(storage.configured_min_free_bytes) }) : t('edu.default_minimum_10_gib'),
        t('edu.space', { free: gib(storage.free_bytes), total: gib(storage.total_bytes), reserve: gib(storage.reserve_bytes), room: gib(storage.upload_headroom_bytes) }),
        ' ', storage.status === 'blocked' ? t('edu.expand') : t('edu.headroom_measured_now_mount_write_permissions_and'),
        storage.upload_directory_exists === false ? t('edu.upload_directory_not_yet_created_measured_its') : '',
      ].join('')
  const rows = [
    { id: 'entitlement', icon: School, label: t('edu.education_entitlement'), detail: t('edu.signed_education_workflow_feature'), ready: value.education_license },
    { id: 'mode', icon: School, label: t('general.education_mode'), detail: value.education_mode ? t('cameraView.enabled') : t('edu.enable_in_settings'), ready: value.education_mode },
    { id: 'sso', icon: KeyRound, label: t('edu.sso_sign_in_configured'), detail: value.oidc.ready ? t('edu.configured', { provider: value.oidc.provider }) : value.oidc.reasons?.join('; ') || t('edu.identity_provider_setup_required'), ready: value.oidc.ready },
    ...(value.oidc.auto_create ? [{ id: 'auto-create', icon: KeyRound, label: t('edu.sso_auto_create_lands_in_this_school'), detail: value.oidc.tenant_reasons?.join('; ') || t('edu.new_sso_accounts_land_in_this_school'), ready: !!value.oidc.tenant_ready }] : []),
    { id: 'classroom', icon: Link2, label: 'Google Classroom', detail: value.classroom.connected ? t('edu.connected', { email: value.classroom.account_email }) : t('edu.optional_not_connected'), ready: value.classroom.connected, optional: true },
    { id: 'pilot', icon: UsersRound, label: t('edu.pilot_class_setup'), detail: value.pilot.complete_centers > 0 ? t('edu.pilot', { count: value.pilot.complete_centers }) : t('edu.add_an_active_student_manager_and_authorized'), ready: value.pilot.complete_centers > 0 },
    { id: 'storage', icon: Printer, label: t('edu.education_upload_storage'), detail: storageDetail, ready: storage?.status === 'ready' },
    { id: 'backup', icon: DatabaseBackup, label: t('edu.backup_workflow'), detail: t('edu.backup', { backend: value.backup.database_backend }), ready: value.backup.verified_workflow_available },
  ]
  return (
    <Card className="border border-[var(--brand-card-border)]">
      <div className="mb-4">
        <h2 className="text-sm font-semibold text-[var(--brand-text-primary)]">{t('edu.poc_readiness')}</h2>
        <p className="mt-1 text-xs text-[var(--brand-text-secondary)]">{t('edu.current_configuration_facts_this_does_not_certify')}</p>
      </div>
      <div className="grid gap-2 md:grid-cols-2 xl:grid-cols-3">
        {rows.map(({ id, icon: Icon, label, detail, ready, optional }) => (
          <div key={id} className="flex items-start gap-3 rounded-md bg-[var(--brand-surface)] p-3">
            <Icon size={17} className="mt-0.5 shrink-0 text-[var(--brand-primary)]" aria-hidden="true" />
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-2">
                <span className="text-xs font-medium text-[var(--brand-text-primary)]">{label}</span>
                <CheckCircle2 size={14} className={ready ? 'text-[var(--status-completed)]' : optional ? 'text-[var(--status-pending)]' : 'text-[var(--status-warning)]'} aria-label={ready ? t('badge.ready') : optional ? t('order.optional') : t('display.attention')} />
              </div>
              <p className="mt-1 break-words text-[11px] text-[var(--brand-text-secondary)]">{detail}</p>
            </div>
          </div>
        ))}
      </div>
    </Card>
  )
}
