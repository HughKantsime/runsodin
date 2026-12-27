import type { Translate } from '../../i18n/translate'
import { useTranslation } from '../../contexts/I18nContext'
import PageState from '../ui/PageState'
import { useState, useEffect } from 'react'
import { Key, Plus, Trash2, Copy, CheckCircle, AlertTriangle, Clock, Loader2 } from 'lucide-react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { apiTokens, getEducationMode, printers } from '../../api'
import { parseServerDate } from '../../utils/shared'
import { getCurrentUser } from '../../permissions'
import type { ApiToken, ManagedSquareGrant, Printer, User } from '../../types'
import { slicerCentersQuery } from '../../pages/auth/slicerConnection'
import { useLicense } from '../../LicenseContext'

const scopeOptions = (t: Translate) => [
  { value: 'read:printers', label: t('apiToken.read_printers') },
  { value: 'write:printers', label: t('apiToken.write_printers') },
  { value: 'read:jobs', label: t('apiToken.read_jobs') },
  { value: 'write:jobs', label: t('apiToken.write_jobs') },
  { value: 'read:spools', label: t('apiToken.read_spools') },
  { value: 'write:spools', label: t('apiToken.write_spools') },
  { value: 'write:tag_scan', label: t('apiToken.scans') },
  { value: 'read:models', label: t('apiToken.read_models') },
  { value: 'write:models', label: t('apiToken.write_models') },
  { value: 'write:production', label: t('apiToken.inspect') },
  { value: 'read:analytics', label: t('apiToken.read_analytics') },
  { value: 'read:cameras', label: t('apiToken.read_cameras') },
  { value: 'read:education', label: t('apiToken.read_education') },
  { value: 'write:education', label: t('apiToken.write_education') },
  { value: 'admin', label: t('apiToken.admin') },
]

function SlicerDestination({ token, user }: { token: ApiToken; user?: User }) {
  const { t } = useTranslation()
  if (user?.id != null) return <NamedSlicerDestination token={token} user={user} />
  if (token.arrival === 'education') return t('apiToken.review')
  return token.printer_id == null ? t('apiToken.any') : t('apiToken.printer')
}

function NamedSlicerDestination({ token, user }: { token: ApiToken; user: User }) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const audience = [user.id, user.role, user.group_id]
  const fleet = client.getQueryData<Printer[]>(['printers', 'active', 'slicer', ...audience])
  const printer = useQuery({
    queryKey: ['slicer-printer', token.printer_id, ...audience],
    queryFn: () => printers.get(token.printer_id!),
    initialData: fleet?.find(item => item.id === token.printer_id),
    staleTime: 30_000,
    retry: false,
    enabled: token.arrival === 'queue' && token.printer_id != null,
  })
  const centers = useQuery({ ...slicerCentersQuery(user), staleTime: 30_000,
    enabled: token.arrival === 'education' && token.cost_center_id != null })
  if (token.arrival === 'education') {
    const center = centers.data?.find(item => item.id === token.cost_center_id)
    if (center) return t('apiToken.center', { name: center.name })
    return centers.isLoading ? t('apiToken.review') : t('apiToken.missing_center')
  }
  if (token.printer_id == null) return t('apiToken.any')
  if (printer.data) return t('apiToken.target', { name: printer.data.name })
  if (printer.error && 'status' in printer.error && printer.error.status === 404) return t('apiToken.removed')
  return printer.isError ? t('apiToken.unavailable') : t('apiToken.queue')
}

function DropFolder({ token, expired, refresh }: { token: ApiToken; expired: boolean; refresh: () => Promise<void> }) {
  const { t, formatLocale } = useTranslation()
  const { tier } = useLicense()
  const [saving, setSaving] = useState(false)
  const [failure, setFailure] = useState('')
  const drop = token.drop
  if (!drop) return null
  const education = tier === 'education' || token.arrival === 'education'
  const stopped = education || expired || !drop.available
  const explanation = education ? t('drop.education') : expired ? null : t('drop.off')
  if (stopped && !drop.enabled) return explanation && <p>{explanation}</p>

  const save = async (enabled: boolean, hold: boolean) => {
    setSaving(true)
    setFailure('')
    try {
      await apiTokens.dropFolder(token.id, enabled, hold)
      await refresh()
    } catch (error) {
      const detail = error instanceof Error && 'detail' in error ? error.detail : null
      const unsupported = detail !== null && typeof detail === 'object'
        && 'code' in detail && detail.code === 'drop_unsupported'
      setFailure(unsupported ? t('drop.unsupported') : t('drop.failed'))
    }
    finally { setSaving(false) }
  }
  const result = drop.last_result === 'slicer.refused' ? t('drop.refused')
    : drop.last_result === 'slicer.changed_after_pickup' ? t('drop.changed')
    : drop.last_result === 'slicer.queued' ? t('drop.queued') : t('drop.stored')
  return (
    <fieldset className="min-w-0 space-y-2" disabled={saving}>
      <legend className="sr-only">{token.name}</legend>
      <label className="flex items-center gap-2 min-h-11 font-medium">
        <input type="checkbox" className="h-5 w-5 shrink-0" checked={drop.enabled}
          aria-describedby={`drop-warning-${token.id}`} onChange={e => save(e.target.checked, drop.hold)} />
        {t('drop.title')}
      </label>
      <p id={`drop-warning-${token.id}`}>{t('drop.warning')}</p>
      {stopped && explanation && <p>{explanation}</p>}
      {drop.enabled && !stopped && <>
        <p>{t('drop.path')} <code className="select-all break-all">{drop.path}</code></p>
        {drop.checked === false && <p>{t('drop.unchecked')}</p>}
        {drop.warning && <p role="alert" className="text-[var(--brand-text-primary)]">{t('drop.missing')}</p>}
        {token.arrival === 'queue' && <label className="flex flex-wrap items-center gap-2">
          {t('drop.onArrival')}
          <select className="max-w-full min-h-11 bg-[var(--brand-input-bg)] rounded px-2"
            value={drop.hold ? 'hold' : 'queue'} onChange={e => save(true, e.target.value === 'hold')}>
            <option value="hold">{t('drop.hold')}</option>
            <option value="queue">{t('drop.queue')}</option>
          </select>
        </label>}
        <div className="flex flex-wrap gap-x-3 items-center">
          <span>{drop.last_at ? t('drop.last', { date: parseServerDate(drop.last_at).toLocaleString(formatLocale), result }) : t('drop.none')}</span>
          <button type="button" className="underline min-h-11" onClick={refresh}>{t('common.refresh')}</button>
        </div>
      </>}
      {saving && <p role="status">{t('common.saving')}</p>}
      {failure && <p role="alert">{failure}</p>}
    </fieldset>
  )
}

export default function APITokenManager({ user }: { user?: User }) {
  const { t, formatLocale } = useTranslation()
  const license = useLicense()
  const role = getCurrentUser()?.role
  const isAdmin = role === 'admin'
  const availableScopes = scopeOptions(t).filter(scope =>
    (scope.value !== 'admin' || isAdmin)
    && (scope.value !== 'write:production' || isAdmin || role === 'operator')
    && (scope.value !== 'write:tag_scan' || isAdmin || role === 'operator'))
  const [educationMode, setEducationMode] = useState(true)
  const [tokens, setTokens] = useState<(ApiToken | ManagedSquareGrant)[]>([])
  const [now, setNow] = useState(Date.now)
  const [loading, setLoading] = useState(true)
  const [showCreate, setShowCreate] = useState(false)
  const [name, setName] = useState('')
  const [scopes, setScopes] = useState([])
  const [expiresDays, setExpiresDays] = useState('')
  const [newToken, setNewToken] = useState(null)
  const [copied, setCopied] = useState(false)
  const [error, setError] = useState('')
  const [actionLoading, setActionLoading] = useState(false)

  const loadTokens = async () => {
    setError('')
    try {
      const data = await apiTokens.list(isAdmin)
      setTokens(data)
    } catch { setError(t('apiToken.load')) }
    setLoading(false)
  }

  useEffect(() => { loadTokens() }, [])
  useEffect(() => {
    if (isAdmin) getEducationMode().then(data => setEducationMode(data.enabled)).catch(() => setEducationMode(true))
  }, [isAdmin])

  useEffect(() => {
    const nextExpiry = tokens.reduce((next, token) => {
      if (!('expires_at' in token)) return next
      const expiry = parseServerDate(token.expires_at).getTime()
      return expiry > now ? Math.min(next, expiry) : next
    }, Infinity)
    if (!Number.isFinite(nextExpiry)) return
    const timer = window.setTimeout(() => setNow(Date.now()), Math.min(nextExpiry - Date.now(), 2_147_483_647))
    return () => window.clearTimeout(timer)
  }, [tokens, now])

  const handleSquareSetup = async (id: number, enabled: boolean) => {
    if (enabled && !window.confirm(t('apiToken.allow'))) return
    setActionLoading(true)
    setError('')
    try {
      const updated = await apiTokens.squareSetup(id, enabled)
      setTokens(previous => previous.filter(token => !(token.id === id && 'owner_username' in token && !enabled))
        .map(token => token.id === id ? { ...token, scopes: updated.scopes } : token))
    } catch (error) {
      setError(error instanceof Error && 'detail' in error && typeof error.detail === 'string'
        ? error.detail : t('apiToken.change_failed'))
    }
    finally { setActionLoading(false) }
  }

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault()
    setError('')
    if (scopes.length === 0) {
      setError(t('apiToken.choose'))
      return
    }
    setActionLoading(true)
    try {
      const data = await apiTokens.create({
        name,
        scopes,
        expires_days: expiresDays ? parseInt(expiresDays) : null,
      })
      setNewToken(data.token)
      setName('')
      setScopes([])
      setExpiresDays('')
      setShowCreate(false)
      loadTokens()
    } catch (err: any) {
      setError(err.message || t('apiToken.create_failed'))
    } finally {
      setActionLoading(false)
    }
  }

  const handleRevoke = async (id: number, display: boolean) => {
    if (!confirm(display ? t('tvLink.confirm') : t('apiToken.revoke'))) return
    try {
      await apiTokens.revoke(id)
      setTokens(tokens.filter(token => token.id !== id))
    } catch { setError(display ? t('tvLink.revokeFailed') : t('apiToken.revoke_failed')) }
  }

  const copyToken = () => {
    navigator.clipboard.writeText(newToken)
    setCopied(true)
    setTimeout(() => setCopied(false), 2000)
  }

  const toggleScope = (scope: string) => {
    setScopes(prev => prev.includes(scope) ? prev.filter(s => s !== scope) : [...prev, scope])
  }

  if (loading) return null

  return (
    <div>
      <div className="flex flex-wrap items-center justify-between mb-4">
        <div className="flex items-center gap-3">
          <Key size={20} className="text-[var(--brand-primary)]" />
          <h3 className="text-lg font-semibold">{t('apiToken.title')}</h3>
        </div>
        {!showCreate && !newToken && (
          <button
            onClick={() => setShowCreate(true)}
            className="flex items-center gap-2 px-3 py-1.5 rounded bg-[var(--brand-primary)] hover:opacity-90 text-white text-sm"
          >
            <Plus size={14} /> {t('apiToken.new')}
          </button>
        )}
      </div>

      <p className="text-sm text-[var(--brand-text-secondary)] mb-4">
        {t('apiToken.intro')}
      </p>
      {isAdmin && <p className="text-sm text-[var(--brand-text-secondary)] mb-4">
        {t('apiToken.square')}
      </p>}

      {error && (
        <PageState kind="error" role="alert" className="mb-4 p-3 bg-red-900/30 border border-red-700 rounded-md flex items-center gap-2 text-sm text-red-400">
          <AlertTriangle size={16} /> {error}
        </PageState>
      )}

      {/* New token reveal */}
      {newToken && (
        <div className="mb-4 p-4 bg-green-900/20 border border-green-700 rounded-md">
          <p className="text-sm text-green-400 mb-2 font-medium">{t('apiToken.once')}</p>
          <div className="flex items-center gap-2">
            <code className="flex-1 text-xs bg-[var(--brand-card-bg)] px-3 py-2 rounded font-mono text-[var(--brand-text-primary)] select-all break-all">
              {newToken}
            </code>
            <button aria-label={t('apiToken.copy')} onClick={copyToken} className="p-2 rounded hover:bg-[var(--brand-input-bg)] text-[var(--brand-text-secondary)] shrink-0">
              {copied ? <CheckCircle size={16} className="text-green-400" /> : <Copy size={16} />}
            </button>
          </div>
          <button onClick={() => setNewToken(null)} className="mt-2 text-xs text-[var(--brand-text-muted)] hover:text-[var(--brand-text-secondary)]">
            {t('frame.dismiss')}
          </button>
        </div>
      )}

      {/* Create form */}
      {showCreate && (
        <form onSubmit={handleCreate} className="mb-4 p-4 bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] space-y-4">
          <div>
            <label htmlFor="api-token-name" className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('apiToken.name')}</label>
            <input
              type="text"
              id="api-token-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded px-3 py-2 text-sm"
              placeholder={t('apiToken.example')}
              required
              autoFocus
            />
          </div>
          <div>
            <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('apiToken.scopes')}</label>
            <div className="flex flex-wrap gap-2">
              {availableScopes.map(s => (
                <button
                  key={s.value}
                  type="button"
                  aria-pressed={scopes.includes(s.value)}
                  onClick={() => toggleScope(s.value)}
                  className={`px-2.5 py-1 rounded text-xs font-medium transition-colors ${
                    scopes.includes(s.value)
                      ? 'bg-[var(--brand-primary)] text-white'
                      : 'bg-[var(--brand-input-bg)] text-[var(--brand-text-secondary)] hover:opacity-80'
                  }`}
                >
                  {s.label}
                </button>
              ))}
            </div>
          </div>
          <div>
            <label htmlFor="api-token-expiry" className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('apiToken.expiry')}</label>
            <input
              type="number"
              id="api-token-expiry"
              min="1"
              max="365"
              value={expiresDays}
              onChange={(e) => setExpiresDays(e.target.value)}
              className="w-32 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded px-3 py-2 text-sm"
              placeholder={t('serial.never')}
            />
          </div>
          <div className="flex flex-wrap gap-2">
            <button
              type="submit"
              disabled={actionLoading || !name.trim() || scopes.length === 0}
              className="flex items-center gap-2 px-4 py-2 rounded bg-[var(--brand-primary)] hover:opacity-90 text-white text-sm disabled:opacity-50"
            >
              {actionLoading ? <Loader2 size={14} className="animate-spin" /> : <Key size={14} />}
              {t('apiToken.create')}
            </button>
            <button
              type="button"
              onClick={() => { setShowCreate(false); setError('') }}
              className="px-4 py-2 rounded bg-[var(--brand-input-bg)] hover:bg-[var(--brand-input-bg)] text-[var(--brand-text-secondary)] text-sm"
            >
              {t('common.cancel')}
            </button>
          </div>
        </form>
      )}

      {/* Token list */}
      {tokens.length > 0 ? (
        <div className="space-y-2">
          {tokens.map(token => {
            const display = token.scopes?.includes('display:tv')
            return (
            <div key={token.id} className="flex flex-wrap items-center justify-between p-3 bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)]">
              <div className="flex-1 min-w-0 max-sm:basis-full max-sm:break-all">
                <div className="flex flex-wrap items-center gap-2 mb-1">
                  <span className="font-medium text-sm">{token.name}</span>
                  {'owner_username' in token
                    ? <span className="text-xs text-[var(--brand-text-muted)]">{t('apiToken.owner', { name: token.owner_username })}</span>
                    : !display && <code className="text-xs text-[var(--brand-text-muted)] font-mono">{token.prefix}...</code>}
                </div>
                {'arrival' in token && token.arrival && <p className="mb-1 text-sm">
                  {token.arrival === 'library' && t('apiToken.library')}
                  {(token.arrival === 'queue' || token.arrival === 'education') && <SlicerDestination token={token} user={user} />}
                </p>}
                <div className="flex flex-wrap gap-1">
                  {(token.scopes || []).map(s => (
                    <span key={s} className="text-xs px-1.5 py-0.5 rounded bg-[var(--brand-input-bg)] text-[var(--brand-text-secondary)]">
                      {s === 'display:tv' ? t('tvLink.kind') : s === 'display:cameras' ? t('tvLink.cameras') : s}
                    </span>
                  ))}
                  {(!token.scopes || token.scopes.length === 0) && (
                    <span className="text-xs text-[var(--brand-text-muted)] italic">{t('apiToken.legacy')}</span>
                  )}
                </div>
                <div className="flex flex-wrap gap-3 mt-1 text-xs text-[var(--brand-text-muted)]">
                  {'expires_at' in token && token.expires_at && (
                    <span className="flex items-center gap-1">
                      <Clock size={10} /> {t('apiToken.expires', { date: parseServerDate(token.expires_at).toLocaleDateString(formatLocale) })}
                    </span>
                  )}
                  {'last_used_at' in token && token.last_used_at && (
                    <span>{t('apiToken.last', { date: parseServerDate(token.last_used_at).toLocaleDateString(formatLocale) })}</span>
                  )}
                </div>
              </div>
              {isAdmin && !display && token.scopes?.length > 0 && !token.scopes.includes('read:cameras') && !token.scopes.includes('submit:slicer') && (
                token.scopes.includes('write:square_setup') || (!('owner_username' in token) && license.hasFeature('products') && !educationMode &&
                  (!token.expires_at || parseServerDate(token.expires_at).getTime() > now))
              ) && <button
                type="button"
                disabled={actionLoading}
                aria-label={token.scopes.includes('write:square_setup') ? t('apiToken.revoke_named', { name: token.name }) : t('apiToken.grant_named', { name: token.name })}
                onClick={() => handleSquareSetup(token.id, !token.scopes.includes('write:square_setup'))}
                className="px-3 py-2 rounded text-sm text-[var(--brand-text-secondary)] hover:bg-[var(--brand-input-bg)] disabled:opacity-50"
              >
                {token.scopes.includes('write:square_setup') ? t('apiToken.remove') : t('apiToken.grant')}
              </button>}
              {(display || !('owner_username' in token)) && <button
                aria-label={display ? t('tvLink.revoke', { name: token.name }) : t('apiToken.revoke_token', { name: token.name })}
                onClick={() => handleRevoke(token.id, display)}
                className="p-2 rounded hover:bg-red-900/30 text-[var(--brand-text-muted)] hover:text-red-400"
              >
                <Trash2 size={14} />
              </button>}
              {'arrival' in token && token.drop && (
                <div className="basis-full min-w-0 mt-2 border-t border-[var(--brand-card-border)] pt-2 text-sm text-[var(--brand-text-secondary)]">
                  <DropFolder token={token} expired={!!token.expires_at && parseServerDate(token.expires_at).getTime() <= now}
                    refresh={loadTokens} />
                </div>
              )}
            </div>
            )
          })}
        </div>
      ) : !showCreate && (
        <p className="text-sm text-[var(--brand-text-muted)] italic">{t('apiToken.empty')}</p>
      )}
    </div>
  )
}
