import { useTranslation } from '../../contexts/I18nContext'
import type { Translate } from '../../i18n/translate'
import { useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { automationHooks } from '../../api/automationHooks'
import { orgs } from '../../api/organizations'
import { useLicense } from '../../LicenseContext'
import { getCurrentUser } from '../../permissions'

const button = 'rounded border border-[var(--brand-card-border)] px-3 py-1.5'
const field = 'block w-full rounded border border-[var(--brand-card-border)] bg-[var(--brand-input-bg)] p-2'
const when = (value: string, locale?: string) => new Date(/(Z|[+-]\d\d:\d\d)$/.test(value) ? value : value + 'Z').toLocaleString(locale)

function eventLabel(code: string, fallback: string, t: Translate) {
  if (t.locale === 'en') return fallback
  switch (code) {
    case 'print_complete': return t('automationHooks.print_completed')
    case 'print_failed': return t('alert_type.print_failed')
    case 'print_paused': return t('alert_type.print_paused')
    case 'print_cancelled': return t('alert_type.print_cancelled')
    case 'printer_error': return t('automationHooks.printer_error')
    case 'spool_low': return t('alerts.spool_low')
    case 'maintenance_overdue': return t('automationHooks.maintenance_overdue')
    case 'job_submitted': return t('alert_type.job_submitted')
    case 'job_approved': return t('alert_type.job_approved')
    case 'job_rejected': return t('alert_type.job_rejected')
    case 'spaghetti_detected': return t('automationHooks.loose_filament_detected')
    case 'first_layer_issue': return t('alert_type.first_layer_issue')
    case 'detachment_detected': return t('alert_type.detachment_detected')
    case 'bed_cooled': return t('alert_type.bed_cooled')
    case 'queue_added': return t('automationHooks.job_added_to_queue')
    case 'queue_skipped': return t('automationHooks.queued_job_skipped')
    case 'queue_failed_start': return t('automationHooks.queued_job_failed_to_start')
    case 'printer_offline': return t('alert_type.printer_offline')
    case 'first_layer_done': return t('automationHooks.first_layer_finished')
    case 'print_started': return t('alert_type.print_started')
    case 'system': return t('automationHooks.system')
    default: return fallback
  }
}

function History({ id, events }: { id: number; events: { event: string; label: string }[] }) {
  const { t } = useTranslation()
  const statusLabel = (code: string) => {
    switch (code) {
      case 'pending': return t('automationHooks.pending')
      case 'delivered': return t('automationHooks.delivered')
      case 'failed': return t('jobEvent.failed')
      default: return code
    }
  }
  const entries = useQuery({ queryKey: ['automation-history', id], queryFn: () => automationHooks.history(id), refetchInterval: 15000 })
  if (entries.isError) return <p role="alert">{t('automationHooks.could_not_load_recent_deliveries')}</p>
  if (!entries.data) return <p>{t('automationHooks.loading_deliveries')}</p>
  return entries.data.length ? <ul className="space-y-2">{entries.data.map(row =>
    <li key={row.id}>{when(row.created_at, t.locale === 'en' ? undefined : t.locale)} · {row.event === 'test' ? t('automationHooks.test_delivery') : eventLabel(row.event, events.find(event => event.event === row.event)?.label || (t.locale === 'en' ? row.event.replace(/_/g, ' ') : row.event), t)} · {statusLabel(row.status)} · {t('automationHooks.attempts_count', { count: row.attempts })}
      {row.last_status_code && ` · HTTP ${row.last_status_code}`}{row.last_error && <p>{row.last_error}</p>}
      {row.delivered_at && <p>{t('automationHooks.delivered_time', { time: when(row.delivered_at, t.locale === 'en' ? undefined : t.locale) })}</p>}
      {row.next_attempt_at && row.attempts > 0 && <p>{t('automationHooks.next_attempt_time', { time: when(row.next_attempt_at, t.locale === 'en' ? undefined : t.locale) })}</p>}
    </li>)}</ul> : <p>{t('automationHooks.no_deliveries_yet')}</p>
}

function HookList({ orgId }: { orgId: number | null }) {
  const { t } = useTranslation()
  const eventNames = (codes: string[]) => {
    const labels = codes.map(code => eventLabel(code, catalog.data?.find(item => item.event === code)?.label ?? code, t))
    return t.locale === 'en' ? labels.join(', ') : new Intl.ListFormat(t.locale).format(labels)
  }
  const cache = useQueryClient()
  const list = useQuery({ queryKey: ['automation-hooks', orgId], queryFn: () => automationHooks.list(orgId), refetchInterval: 30000 })
  const catalog = useQuery({ queryKey: ['automation-events'], queryFn: automationHooks.events })
  const [adding, setAdding] = useState(false)
  const [secret, setSecret] = useState('')
  const secretText = useRef<HTMLElement>(null)
  const [name, setName] = useState('')
  const [url, setUrl] = useState('')
  const [selected, setSelected] = useState<string[]>([])
  const [expanded, setExpanded] = useState<number | null>(null)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  async function act(action: () => Promise<void>) {
    setBusy(true)
    setError('')
    setMessage('')
    try { await action() }
    catch (err) { setError(err instanceof Error ? err.message : t('automationHooks.could_not_finish_this_action')) }
    finally { setBusy(false) }
  }
  async function copySecret() {
    try {
      await navigator.clipboard.writeText(secret)
    } catch {
      // Self-hosted HTTP installations may lack the secure-context clipboard API.
      if (secretText.current) window.getSelection()?.selectAllChildren(secretText.current)
      if (!document.execCommand?.('copy')) throw new Error(t('automationHooks.select_the_secret_and_copy_it_manually'))
    }
    setMessage(t('automationHooks.secret_copied'))
  }
  const refresh = () => cache.invalidateQueries({ queryKey: ['automation-hooks', orgId] })
  return <div className="space-y-3">
    {list.isError && <p role="alert">{t('automationHooks.could_not_load_automation_hooks')}</p>}
    {list.isLoading && <p>{t('automationHooks.loading_hooks')}</p>}
    {list.data?.length === 0 && <p>{t('automationHooks.no_automation_hooks_yet')}</p>}
    {list.data?.map(hook => <article key={hook.id} className="space-y-2 border-t py-3 break-words">
      <h3 className="font-semibold">{hook.name}</h3>
      <p className="break-all">{hook.target_url}</p>
      <p>{eventNames(hook.events)}</p>
      <p>{hook.is_enabled ? t('automationHooks.active') : t('admin.disabled')}{hook.disabled_reason && ` · ${hook.disabled_reason}`}</p>
      <p>{t('automationHooks.last_delivery')} {hook.last_delivery_at ? when(hook.last_delivery_at, t.locale === 'en' ? undefined : t.locale) : t('automationHooks.none_yet')}</p>
      <div className="hidden flex-wrap gap-2 md:flex">
        <button className={button} disabled={busy || !hook.is_enabled} onClick={() => act(async () => {
          const delivery = await automationHooks.test(hook.id)
          setMessage(t('automationHooks.test_delivery_id_queued', { id: delivery.id }))
          await cache.invalidateQueries({ queryKey: ['automation-history', hook.id] })
        })}>{t('automationHooks.send_test')}</button>
        <button className={button} disabled={busy} onClick={() => act(async () => {
          await automationHooks.enable(hook.id, !hook.is_enabled)
          await refresh()
        })}>{hook.is_enabled ? t('printers.disable') : t('printers.enable')}</button>
        <button className={button} disabled={busy} onClick={() => {
          if (window.confirm(t('automationHooks.delete_name_and_its_delivery_history', { name: hook.name }))) void act(async () => {
            await automationHooks.remove(hook.id)
            setSecret('')
            await refresh()
          })
        }}>{t('common.delete')}</button>
      </div>
      <button className={button} aria-expanded={expanded === hook.id} onClick={() => setExpanded(expanded === hook.id ? null : hook.id)}>{t('automationHooks.recent_deliveries')}</button>
      {expanded === hook.id && <History id={hook.id} events={catalog.data ?? []} />}
    </article>)}
    <div className="hidden space-y-3 md:block">
      {secret && <div className="space-y-2">
        <p>{t('automationHooks.this_is_shown_once_odin_signs_every')}</p>
        <code ref={secretText} className="block break-all">{secret}</code>
        <button className={button} onClick={() => act(copySecret)}>{t('automationHooks.copy_secret')}</button>{' '}
        <button className={button} onClick={() => { setSecret(''); setMessage('') }}>{t('alerts.dismiss')}</button>
      </div>}
      {!adding ? <button className={button} onClick={() => { setSecret(''); setAdding(true) }}>{t('automationHooks.add_hook')}</button> :
        <form className="space-y-3" onSubmit={event => {
          event.preventDefault()
          void act(async () => {
            const result = await automationHooks.create(orgId, { name: name.trim() || undefined, target_url: url, events: selected })
            setSecret(result.secret)
            setAdding(false)
            setName(''); setUrl(''); setSelected([])
            await refresh()
          })
        }}>
          <label className="block">{t('automationHooks.name_optional')}<input className={field} maxLength={100} value={name} onChange={e => setName(e.target.value)} /></label>
          <label className="block">{t('automationHooks.web_address')}<input className={field} type="url" required value={url} onChange={e => setUrl(e.target.value)} /></label>
          <p>{t('automationHooks.paste_the_address_of_a_webhook_trigger')}</p>
          <fieldset><legend>{t('automationHooks.events')}</legend>{catalog.data?.map(item => <label className="block" key={item.event}>
            <input type="checkbox" checked={selected.includes(item.event)} onChange={e => setSelected(e.target.checked ?
              [...selected, item.event] : selected.filter(event => event !== item.event))} /> {eventLabel(item.event, item.label, t)}
          </label>)}</fieldset>
          {catalog.isError && <p role="alert">{t('automationHooks.could_not_load_events')}</p>}
          <button className={button} disabled={busy || !selected.length}>{t('automationHooks.create_hook')}</button>{' '}
          <button className={button} type="button" disabled={busy} onClick={() => { setAdding(false); setUrl(''); setName(''); setSelected([]) }}>{t('common.cancel')}</button>
        </form>}
    </div>
    {error && <p role="alert">{error}</p>}{message && <p role="status">{message}</p>}
  </div>
}

function SettingsSection({ platform, group }: { platform: boolean; group: number | null }) {
  const { t } = useTranslation()
  const [orgId, setOrgId] = useState(group)
  const chooseOrg = useLicense().hasFeature('user_groups') && platform
  const organizations = useQuery({ queryKey: ['automation-organizations'], queryFn: orgs.list, enabled: chooseOrg })
  const settings = useQuery({ queryKey: ['automation-settings'], queryFn: automationHooks.settings, enabled: platform })
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  return <section className="my-4 min-w-0 space-y-3 rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-card-bg)] p-4">
    <h2 className="text-lg font-semibold">{t('automationHooks.automation_hooks')}</h2>
    {chooseOrg && <label className="block">{t('automationHooks.scope')}<select className={field} value={orgId ?? ''} onChange={e => setOrgId(Number(e.target.value) || null)}>
      <option value="">{t('automationHooks.installation_wide')}</option>{organizations.data?.map(org => <option key={org.id} value={org.id}>{org.name}</option>)}
    </select></label>}
    {organizations.isError && <p role="alert">{t('libraryFolders.could_not_load_organizations')}</p>}
    <HookList key={orgId ?? 'installation'} orgId={orgId} />
    {platform && <div className="hidden border-t pt-3 md:block">
      <label><input type="checkbox" disabled={!settings.data || saving} checked={!!settings.data?.allow_private} onChange={async e => {
        const enabled = e.target.checked
        setSaving(true); setError('')
        try { await automationHooks.setPrivate(enabled); await settings.refetch() }
        catch { setError(t('webhook.could_not_change_the_private_network_setting')) }
        finally { setSaving(false) }
      }} /> {t('automationHooks.allow_automation_hooks_to_send_to_private')}</label>
      <p>{t('automationHooks.turning_this_on_lets_hook_administrators_send')}</p>
      {(error || settings.isError) && <p role="alert">{error || t('webhook.could_not_load_the_private_network_setting')}</p>}
    </div>}
  </section>
}

export default function AutomationHooks() {
  const license = useLicense()
  const user = getCurrentUser()
  if (!license.hasFeature('webhooks') || user?.role !== 'admin') return null
  return <SettingsSection key={user.group_id ?? 'installation'} platform={!user.group_id} group={user.group_id ?? null} />
}
