import { useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { automationHooks } from '../../api/automationHooks'
import { orgs } from '../../api/organizations'
import { useLicense } from '../../LicenseContext'
import { getCurrentUser } from '../../permissions'

const button = 'rounded border border-[var(--brand-card-border)] px-3 py-1.5'
const field = 'block w-full rounded border border-[var(--brand-card-border)] bg-[var(--brand-input-bg)] p-2'
const when = (value: string) => new Date(/(Z|[+-]\d\d:\d\d)$/.test(value) ? value : value + 'Z').toLocaleString()

function History({ id, events }: { id: number; events: { event: string; label: string }[] }) {
  const entries = useQuery({ queryKey: ['automation-history', id], queryFn: () => automationHooks.history(id), refetchInterval: 15000 })
  if (entries.isError) return <p role="alert">Could not load recent deliveries.</p>
  if (!entries.data) return <p>Loading deliveries…</p>
  return entries.data.length ? <ul className="space-y-2">{entries.data.map(row =>
    <li key={row.id}>{when(row.created_at)} · {row.event === 'test' ? 'Test delivery' : events.find(event => event.event === row.event)?.label || row.event.replace(/_/g, ' ')} · {row.status} · Attempts {row.attempts}
      {row.last_status_code && ` · HTTP ${row.last_status_code}`}{row.last_error && <p>{row.last_error}</p>}
      {row.delivered_at && <p>Delivered {when(row.delivered_at)}</p>}
      {row.next_attempt_at && row.attempts > 0 && <p>Next attempt {when(row.next_attempt_at)}</p>}
    </li>)}</ul> : <p>No deliveries yet.</p>
}

function HookList({ orgId }: { orgId: number | null }) {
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
    catch (err) { setError(err instanceof Error ? err.message : 'Could not finish this action.') }
    finally { setBusy(false) }
  }
  async function copySecret() {
    try {
      await navigator.clipboard.writeText(secret)
    } catch {
      // Self-hosted HTTP installations may lack the secure-context clipboard API.
      if (secretText.current) window.getSelection()?.selectAllChildren(secretText.current)
      if (!document.execCommand?.('copy')) throw new Error('Select the secret and copy it manually.')
    }
    setMessage('Secret copied.')
  }
  const refresh = () => cache.invalidateQueries({ queryKey: ['automation-hooks', orgId] })
  return <div className="space-y-3">
    {list.isError && <p role="alert">Could not load automation hooks.</p>}
    {list.isLoading && <p>Loading hooks…</p>}
    {list.data?.length === 0 && <p>No automation hooks yet.</p>}
    {list.data?.map(hook => <article key={hook.id} className="space-y-2 border-t py-3 break-words">
      <h3 className="font-semibold">{hook.name}</h3>
      <p className="break-all">{hook.target_url}</p>
      <p>{hook.events.map(event => catalog.data?.find(item => item.event === event)?.label ?? event).join(', ')}</p>
      <p>{hook.is_enabled ? 'Active' : 'Disabled'}{hook.disabled_reason && ` · ${hook.disabled_reason}`}</p>
      <p>Last delivery · {hook.last_delivery_at ? when(hook.last_delivery_at) : 'None yet'}</p>
      <div className="hidden flex-wrap gap-2 md:flex">
        <button className={button} disabled={busy || !hook.is_enabled} onClick={() => act(async () => {
          const delivery = await automationHooks.test(hook.id)
          setMessage(`Test delivery ${delivery.id} queued.`)
          await cache.invalidateQueries({ queryKey: ['automation-history', hook.id] })
        })}>Send test</button>
        <button className={button} disabled={busy} onClick={() => act(async () => {
          await automationHooks.enable(hook.id, !hook.is_enabled)
          await refresh()
        })}>{hook.is_enabled ? 'Disable' : 'Enable'}</button>
        <button className={button} disabled={busy} onClick={() => {
          if (window.confirm(`Delete “${hook.name}” and its delivery history?`)) void act(async () => {
            await automationHooks.remove(hook.id)
            setSecret('')
            await refresh()
          })
        }}>Delete</button>
      </div>
      <button className={button} aria-expanded={expanded === hook.id} onClick={() => setExpanded(expanded === hook.id ? null : hook.id)}>Recent deliveries</button>
      {expanded === hook.id && <History id={hook.id} events={catalog.data ?? []} />}
    </article>)}
    <div className="hidden space-y-3 md:block">
      {secret && <div className="space-y-2">
        <p>This is shown once. ODIN signs every delivery with it.</p>
        <code ref={secretText} className="block break-all">{secret}</code>
        <button className={button} onClick={() => act(copySecret)}>Copy secret</button>{' '}
        <button className={button} onClick={() => { setSecret(''); setMessage('') }}>Dismiss</button>
      </div>}
      {!adding ? <button className={button} onClick={() => { setSecret(''); setAdding(true) }}>Add hook</button> :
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
          <label className="block">Name (optional)<input className={field} maxLength={100} value={name} onChange={e => setName(e.target.value)} /></label>
          <label className="block">Web address<input className={field} type="url" required value={url} onChange={e => setUrl(e.target.value)} /></label>
          <p>Paste the address of a webhook trigger.</p>
          <fieldset><legend>Events</legend>{catalog.data?.map(item => <label className="block" key={item.event}>
            <input type="checkbox" checked={selected.includes(item.event)} onChange={e => setSelected(e.target.checked ?
              [...selected, item.event] : selected.filter(event => event !== item.event))} /> {item.label}
          </label>)}</fieldset>
          {catalog.isError && <p role="alert">Could not load events.</p>}
          <button className={button} disabled={busy || !selected.length}>Create hook</button>{' '}
          <button className={button} type="button" disabled={busy} onClick={() => { setAdding(false); setUrl(''); setName(''); setSelected([]) }}>Cancel</button>
        </form>}
    </div>
    {error && <p role="alert">{error}</p>}{message && <p role="status">{message}</p>}
  </div>
}

function SettingsSection({ platform, group }: { platform: boolean; group: number | null }) {
  const [orgId, setOrgId] = useState(group)
  const chooseOrg = useLicense().hasFeature('user_groups') && platform
  const organizations = useQuery({ queryKey: ['automation-organizations'], queryFn: orgs.list, enabled: chooseOrg })
  const settings = useQuery({ queryKey: ['automation-settings'], queryFn: automationHooks.settings, enabled: platform })
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  return <section className="my-4 min-w-0 space-y-3 rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-card-bg)] p-4">
    <h2 className="text-lg font-semibold">Automation hooks</h2>
    {chooseOrg && <label className="block">Scope<select className={field} value={orgId ?? ''} onChange={e => setOrgId(Number(e.target.value) || null)}>
      <option value="">Installation-wide</option>{organizations.data?.map(org => <option key={org.id} value={org.id}>{org.name}</option>)}
    </select></label>}
    {organizations.isError && <p role="alert">Could not load organizations.</p>}
    <HookList key={orgId ?? 'installation'} orgId={orgId} />
    {platform && <div className="hidden border-t pt-3 md:block">
      <label><input type="checkbox" disabled={!settings.data || saving} checked={!!settings.data?.allow_private} onChange={async e => {
        const enabled = e.target.checked
        setSaving(true); setError('')
        try { await automationHooks.setPrivate(enabled); await settings.refetch() }
        catch { setError('Could not change the private network setting.') }
        finally { setSaving(false) }
      }} /> Allow automation hooks to send to private network addresses</label>
      <p>Turning this on lets hook administrators send farm events to services on your local network.</p>
      {(error || settings.isError) && <p role="alert">{error || 'Could not load the private network setting.'}</p>}
    </div>}
  </section>
}

export default function AutomationHooks() {
  const license = useLicense()
  const user = getCurrentUser()
  if (!license.hasFeature('webhooks') || user?.role !== 'admin') return null
  return <SettingsSection key={user.group_id ?? 'installation'} platform={!user.group_id} group={user.group_id ?? null} />
}
