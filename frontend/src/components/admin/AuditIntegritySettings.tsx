import { useTranslation } from '../../contexts/I18nContext'
import { controlledDownload } from '../../api/controlledDownload'
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useLicense } from '../../LicenseContext'
import { getCurrentUser } from '../../permissions'
import { Button, Input, Select, Textarea } from '../ui'
import { auditIntegrity, DestinationInput, SiemDestination } from '../../api/auditIntegrity'

const empty: DestinationInput = { name: '', kind: 'webhook', endpoint: '', enabled: false, tls: true }

export default function AuditIntegritySettings() {
  const { t } = useTranslation()
  const license = useLicense()
  const user = getCurrentUser()
  const allowed = user?.role === 'admin' && !user?.group_id
  if (!allowed) return null
  if (!license.hasFeature('siem_stream') || !license.hasFeature('audit_integrity')) {
    return <section className="mt-8"><h2>{t('auditIntegrity.enterprise_audit_security')}</h2><p>{t('auditIntegrity.tamper_evident_audit_verification_signed_exports_and')}</p></section>
  }
  return <Controls />
}

function Controls() {
  const { t } = useTranslation()
  const cache = useQueryClient()
  const [editing, setEditing] = useState('new')
  const [form, setForm] = useState<DestinationInput>(empty)
  const [acknowledgeSave, setAcknowledgeSave] = useState(false)
  const [from, setFrom] = useState('')
  const [to, setTo] = useState('')
  const [message, setMessage] = useState('')
  const [restoreReason, setRestoreReason] = useState('')
  const [keyringReason, setKeyringReason] = useState('')
  const list = useQuery({ queryKey: ['siem'], queryFn: auditIntegrity.list, refetchInterval: 30000 })
  const verify = useMutation({ mutationFn: auditIntegrity.verify })
  const initialize = useMutation({ mutationFn: () => auditIntegrity.initializeKeyring(keyringReason), onSuccess: () => {
    setMessage(t('auditIntegrity.audit_keyring_initialized_and_alert_recorded_earlier'))
    setKeyringReason(''); verify.mutate()
  } })
  const accept = useMutation({ mutationFn: () => auditIntegrity.acceptRestoreBaseline(restoreReason), onSuccess: () => {
    setMessage(t('auditIntegrity.restore_baseline_accepted_and_recorded_previous_signed'))
    setRestoreReason(''); verify.mutate()
  } })
  const save = useMutation({ mutationFn: () => auditIntegrity.save(editing, {
    ...form, ...(acknowledgeSave ? { acknowledge_controlled: true } : {}),
  }), onSuccess: () => {
    setForm(empty); setEditing('new'); setAcknowledgeSave(false); setMessage(t('auditIntegrity.destination_saved')); cache.invalidateQueries({ queryKey: ['siem'] })
  } })
  const acknowledge = useMutation({ mutationFn: auditIntegrity.acknowledge, onSuccess: () => {
    setMessage(t('auditIntegrity.destination_acknowledged_you_can_now_enable_delivery'))
    cache.invalidateQueries({ queryKey: ['siem'] })
  } })
  const remove = useMutation({ mutationFn: auditIntegrity.remove, onSuccess: () => cache.invalidateQueries({ queryKey: ['siem'] }) })
  function edit(d: SiemDestination) {
    setAcknowledgeSave(false)
    setEditing(d.id); setForm({ name: d.name, kind: d.kind, endpoint: d.endpoint, enabled: !!d.enabled, tls: !!d.tls, ca_bundle: d.ca_bundle })
  }
  function changeTarget(values: Partial<DestinationInput>) {
    setAcknowledgeSave(false); setForm({ ...form, ...values })
  }
  return <section className="mt-8 space-y-4" aria-label={t('auditIntegrity.audit_security')}>
    <h2 className="text-lg font-semibold">{t('auditIntegrity.audit_integrity_siem')}</h2>
    <p>{t('auditIntegrity.daily_verification_detects_changed_or_missing_audit')}</p>
    <Button variant="secondary" onClick={() => verify.mutate()} disabled={verify.isPending}>{t('auditIntegrity.verify_audit_chain')}</Button>
    {verify.data?.status === 'audit_key_missing' && <form className="space-y-2" onSubmit={e => {
      e.preventDefault(); initialize.mutate()
    }}>
      <p role="alert">{t('auditIntegrity.audit_signing_keys_are_missing_recover_the')}</p>
      <p>{t('auditIntegrity.if_the_original_keys_cannot_be_restored')}</p>
      <Input label={t('auditIntegrity.keyring_initialization_reason')} required minLength={10} maxLength={1000} value={keyringReason} onChange={e => setKeyringReason(e.target.value)} />
      <Button type="submit" disabled={initialize.isPending || keyringReason.trim().length < 10}>{t('auditIntegrity.initialize_audit_keyring')}</Button>
    </form>}
    {verify.data && verify.data.status !== 'audit_key_missing' && <p role="status">{verify.data.ok ? t('auditIntegrity.verified_count_rows', { count: verify.data.rows }) : t('auditIntegrity.integrity_failure_at_row_row_reason', { row: verify.data.first_break ?? t('auditIntegrity.chain_head'), reason: verify.data.reason })}</p>}
    {!!verify.data?.breaks?.length && <ul aria-label={t('auditIntegrity.integrity_breaks')}>{verify.data.breaks.map(b => <li key={b.fingerprint}>{t('auditIntegrity.row_row_reason_status', { row: b.row_id ?? t('auditIntegrity.chain_evidence'), reason: b.reason, status: b.known ? t('auditIntegrity.known') : t('auditIntegrity.new') })}</li>)}</ul>}
    {verify.data?.breaks?.some(b => b.reason.startsWith('signed_head') || b.reason.startsWith('status_')) && <form onSubmit={e => {
      e.preventDefault(); accept.mutate()
    }} className="space-y-2">
      <p>{t('auditIntegrity.after_investigating_a_restore_accept_this_database')}</p>
      <Input label={t('auditIntegrity.restore_acceptance_reason')} required minLength={10} maxLength={1000} value={restoreReason} onChange={e => setRestoreReason(e.target.value)} />
      <Button type="submit" disabled={accept.isPending || restoreReason.trim().length < 10}>{t('auditIntegrity.accept_restore_baseline')}</Button>
    </form>}
    <div className="flex gap-3 flex-wrap items-end">
      <Input label={t('auditIntegrity.export_from')} aria-label={t('auditIntegrity.export_from')} type="date" value={from} onChange={e => setFrom(e.target.value)} />
      <Input label={t('auditIntegrity.export_through')} aria-label={t('auditIntegrity.export_through')} type="date" value={to} onChange={e => setTo(e.target.value)} />
      {from && to && from <= to && <a href={`/api/export/audit-logs/jsonl?date_from=${from}&date_to=${to}&bundle=true`} className="inline-flex items-center rounded-md border border-[var(--brand-card-border)] px-3.5 py-1.5 text-sm font-medium text-[var(--brand-text-secondary)] hover:bg-[var(--brand-surface)]" onClick={async e => {
        e.preventDefault()
        try {
          const response = await controlledDownload(e.currentTarget.href, 'signed audit export', t)
          if (!response.ok) throw new Error(t('auditIntegrity.signed_audit_export_failed'))
          const url = URL.createObjectURL(await response.blob())
          const link = document.createElement('a'); link.href = url; link.download = 'audit-export.zip'; link.click()
          setTimeout(() => URL.revokeObjectURL(url), 1000)
        } catch (error) { setMessage((error as Error).message) }
      }}>{t('auditIntegrity.download_signed_json_lines')}</a>}
    </div>
    <p className="text-sm">{t('auditIntegrity.the_download_includes_json_lines_the_detached')}</p>
    <h3 className="font-medium">{t('auditIntegrity.siem_destinations')}</h3>
    <p>{t('auditIntegrity.acknowledge_a_destination_as_part_of_your')}</p>
    {list.isPending && <p>{t('auditIntegrity.loading_destinations')}</p>}
    {list.data?.length === 0 && <p>{t('auditIntegrity.no_destinations_configured_streaming_is_disabled_until')}</p>}
    {list.data?.map(d => <div key={d.id} className="border rounded p-3 space-y-2">
      <p>{d.name} · {d.enabled ? t('auditIntegrity.enabled') : t('admin.disabled')} · {t('auditIntegrity.count_pending', { count: d.pending })}</p>
      <p>{t('auditIntegrity.last_success_success_last_error_error', { success: d.last_success || t('serial.never'), error: d.last_error || t('common.none') })}</p>
      {d.controlled_acknowledgement
        ? <p>{t('auditIntegrity.controlled_audit_access_acknowledged_by_user_at', { user: d.controlled_acknowledgement.user_id === null ? t('auditIntegrity.an_erased_user') : t('auditIntegrity.user', { id: d.controlled_acknowledgement.user_id }), time: d.controlled_acknowledgement.acknowledged_at })}</p>
        : <><p>{t('auditIntegrity.controlled_audit_access_requires_acknowledgement')}</p><Button disabled={acknowledge.isPending} onClick={() => {
          if (window.confirm(t('auditIntegrity.acknowledge_name_endpoint_as_inside_your_trusted', { name: d.name, endpoint: d.endpoint }))) acknowledge.mutate(d.id)
        }}>{t('auditIntegrity.acknowledge_name', { name: d.name })}</Button></>}
      <Button variant="secondary" onClick={() => edit(d)}>{t('auditIntegrity.edit_name', { name: d.name })}</Button>{' '}
      <Button variant="danger" disabled={remove.isPending} onClick={() => {
        if (window.confirm(t('auditIntegrity.delete_this_destination_and_discard_its_pending'))) remove.mutate(d.id)
      }}>{t('auditIntegrity.delete_name', { name: d.name })}</Button>
    </div>)}
    <form className="space-y-3" onSubmit={e => { e.preventDefault(); setMessage(''); save.mutate() }}>
      <h3>{editing === 'new' ? t('auditIntegrity.add_destination') : t('auditIntegrity.edit_destination')}</h3>
      <Input label={t('common.name')} required maxLength={100} value={form.name} onChange={e => setForm({ ...form, name: e.target.value })} />
      <Select label={t('auditIntegrity.transport')} value={form.kind} onChange={e => changeTarget({ kind: e.target.value as DestinationInput['kind'], endpoint: '', secret: undefined })}>
        <option value="webhook">{t('auditIntegrity.https_webhook')}</option><option value="syslog">Syslog TCP (RFC 5424)</option>
      </Select>
      <Input label={t('auditIntegrity.endpoint')} required placeholder={form.kind === 'webhook' ? 'https://siem.example/events' : 'syslog://siem.example:6514'} value={form.endpoint} onChange={e => changeTarget({ endpoint: e.target.value })} />
      {form.kind === 'webhook' ? <Input label={t('auditIntegrity.hmac_secret_32_characters_leave_blank_to')} type="password" autoComplete="new-password" minLength={32} value={form.secret || ''} onChange={e => changeTarget({ secret: e.target.value || undefined })} />
        : <label className="block"><input type="checkbox" checked={form.tls} onChange={e => changeTarget({ tls: e.target.checked })} /> {t('auditIntegrity.use_tls_with_certificate_verification')}</label>}
      {(form.kind === 'webhook' || form.tls) && <Textarea label={t('auditIntegrity.private_ca_bundle_optional_pem')} rows={2} value={form.ca_bundle || ''} onChange={e => changeTarget({ ca_bundle: e.target.value || null })} />}
      <p className="text-sm">{t('auditIntegrity.a_custom_ca_bundle_replaces_the_default')}</p>
      <label className="block"><input type="checkbox" checked={form.enabled} onChange={e => setForm({ ...form, enabled: e.target.checked })} /> {t('auditIntegrity.enable_delivery_of_new_audit_events')}</label>
      <label className="block"><input type="checkbox" checked={acknowledgeSave} onChange={e => setAcknowledgeSave(e.target.checked)} /> {t('auditIntegrity.i_acknowledge_this_destination_and_its_current')}</label>
      <Button type="submit" disabled={save.isPending}>{t('auditIntegrity.save_destination')}</Button>{' '}
      {editing !== 'new' && <Button variant="secondary" type="button" onClick={() => { setEditing('new'); setForm(empty); setAcknowledgeSave(false) }}>{t('auditIntegrity.cancel_edit')}</Button>}
    </form>
    {message && <p role="status">{message}</p>}
    {[list.error, verify.error, save.error, acknowledge.error, remove.error, accept.error, initialize.error].filter(Boolean).map((e, i) => <p role="alert" key={i}>{(e as Error).message}</p>)}
  </section>
}
