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

const AVAILABLE_SCOPES = [
  { value: 'read:printers', label: 'Read Printers' },
  { value: 'write:printers', label: 'Write Printers' },
  { value: 'read:jobs', label: 'Read Jobs' },
  { value: 'write:jobs', label: 'Write Jobs' },
  { value: 'read:spools', label: 'Read Spools' },
  { value: 'write:spools', label: 'Write Spools' },
  { value: 'write:tag_scan', label: 'Tag reader scans — Lets a tag reader report scans. Nothing else.' },
  { value: 'read:models', label: 'Read Models' },
  { value: 'write:models', label: 'Write Models' },
  { value: 'write:production', label: 'Record production inspections and send accepted stock to Square' },
  { value: 'read:analytics', label: 'Read Analytics' },
  { value: 'read:cameras', label: 'Read Cameras (OBS overlay only: must be the sole scope, up to 365 days)' },
  { value: 'read:education', label: 'Read Education' },
  { value: 'write:education', label: 'Write Education' },
  { value: 'admin', label: 'Full Admin' },
]

function SlicerDestination({ token, user }: { token: ApiToken; user?: User }) {
  if (user?.id != null) return <NamedSlicerDestination token={token} user={user} />
  if (token.arrival === 'education') return 'Teacher review'
  return token.printer_id == null ? 'Print queue · Any printer' : 'Print queue · a printer'
}

function NamedSlicerDestination({ token, user }: { token: ApiToken; user: User }) {
  const client = useQueryClient()
  const audience = [user.id, user.role, user.group_id]
  const fleet = client.getQueryData<Printer[]>(['slicer-printers', ...audience])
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
    if (center) return 'Teacher review · ' + center.name
    return centers.isLoading ? 'Teacher review' : 'Teacher review · Cost center unavailable'
  }
  if (token.printer_id == null) return 'Print queue · Any printer'
  if (printer.data) return 'Print queue · ' + printer.data.name
  if (printer.error && 'status' in printer.error && printer.error.status === 404) return 'Print queue · a printer that was removed'
  return printer.isError ? 'Print queue · Printer unavailable' : 'Print queue'
}

export default function APITokenManager({ user }: { user?: User }) {
  const license = useLicense()
  const role = getCurrentUser()?.role
  const isAdmin = role === 'admin'
  const availableScopes = AVAILABLE_SCOPES.filter(scope =>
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
    try {
      const data = await apiTokens.list(isAdmin)
      setTokens(data)
    } catch { setError('Unable to load API tokens. Try again.') }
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
    if (enabled && !window.confirm("Allow this token to map new products to Square and record their first stock baseline in ODIN?")) return
    setActionLoading(true)
    setError('')
    try {
      const updated = await apiTokens.squareSetup(id, enabled)
      setTokens(previous => previous.filter(token => !(token.id === id && 'owner_username' in token && !enabled))
        .map(token => token.id === id ? { ...token, scopes: updated.scopes } : token))
    } catch (error) {
      setError(error instanceof Error && 'detail' in error && typeof error.detail === 'string'
        ? error.detail : 'Unable to change Square setup permission. Reload the token list and try again.')
    }
    finally { setActionLoading(false) }
  }

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault()
    setError('')
    if (scopes.length === 0) {
      setError('Select at least one permission for this token.')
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
      setError(err.message || 'Failed to create token')
    } finally {
      setActionLoading(false)
    }
  }

  const handleRevoke = async (id) => {
    if (!confirm('Revoke this token? This cannot be undone.')) return
    try {
      await apiTokens.revoke(id)
      setTokens(tokens.filter(t => t.id !== id))
    } catch { setError('Unable to revoke this token. Try again.') }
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
      <div className="flex items-center justify-between mb-4">
        <div className="flex items-center gap-3">
          <Key size={20} className="text-[var(--brand-primary)]" />
          <h3 className="text-lg font-semibold">API Tokens</h3>
        </div>
        {!showCreate && !newToken && (
          <button
            onClick={() => setShowCreate(true)}
            className="flex items-center gap-2 px-3 py-1.5 rounded bg-[var(--brand-primary)] hover:opacity-90 text-white text-sm"
          >
            <Plus size={14} /> New Token
          </button>
        )}
      </div>

      <p className="text-sm text-[var(--brand-text-secondary)] mb-4">
        Create personal API tokens with specific permissions for scripts, integrations, and CI/CD.
      </p>
      {isAdmin && <p className="text-sm text-[var(--brand-text-secondary)] mb-4">
        Square setup permission is off by default. It allows this administrator's token to map products that have no mapping and record their first stock baseline in ODIN. Repeating the same mapping changes nothing. Changing a mapping or baseline needs a signed-in administrator. The baseline must match Square's live count; if Square cannot be read or ITAR mode is on, nothing is changed. The baseline time must be no more than 15 minutes old and no more than 60 seconds in the future. It does not write to Square. Each call needs an approval note naming who approved, where and when. The approval note is a record, not a verification. ODIN does not check the approval.
      </p>}

      {error && (
        <PageState kind="error" role="alert" className="mb-4 p-3 bg-red-900/30 border border-red-700 rounded-md flex items-center gap-2 text-sm text-red-400">
          <AlertTriangle size={16} /> {error}
        </PageState>
      )}

      {/* New token reveal */}
      {newToken && (
        <div className="mb-4 p-4 bg-green-900/20 border border-green-700 rounded-md">
          <p className="text-sm text-green-400 mb-2 font-medium">Token created. Copy it now. It won't be shown again.</p>
          <div className="flex items-center gap-2">
            <code className="flex-1 text-xs bg-[var(--brand-card-bg)] px-3 py-2 rounded font-mono text-[var(--brand-text-primary)] select-all break-all">
              {newToken}
            </code>
            <button aria-label="Copy API token" onClick={copyToken} className="p-2 rounded hover:bg-[var(--brand-input-bg)] text-[var(--brand-text-secondary)] shrink-0">
              {copied ? <CheckCircle size={16} className="text-green-400" /> : <Copy size={16} />}
            </button>
          </div>
          <button onClick={() => setNewToken(null)} className="mt-2 text-xs text-[var(--brand-text-muted)] hover:text-[var(--brand-text-secondary)]">
            Dismiss
          </button>
        </div>
      )}

      {/* Create form */}
      {showCreate && (
        <form onSubmit={handleCreate} className="mb-4 p-4 bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] space-y-4">
          <div>
            <label htmlFor="api-token-name" className="block text-sm text-[var(--brand-text-secondary)] mb-1">Token name</label>
            <input
              type="text"
              id="api-token-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded px-3 py-2 text-sm"
              placeholder="e.g. CI Pipeline, Monitoring Script"
              required
              autoFocus
            />
          </div>
          <div>
            <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">Scopes</label>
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
            <label htmlFor="api-token-expiry" className="block text-sm text-[var(--brand-text-secondary)] mb-1">Expires in (days, blank = never)</label>
            <input
              type="number"
              id="api-token-expiry"
              min="1"
              max="365"
              value={expiresDays}
              onChange={(e) => setExpiresDays(e.target.value)}
              className="w-32 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded px-3 py-2 text-sm"
              placeholder="Never"
            />
          </div>
          <div className="flex gap-2">
            <button
              type="submit"
              disabled={actionLoading || !name.trim() || scopes.length === 0}
              className="flex items-center gap-2 px-4 py-2 rounded bg-[var(--brand-primary)] hover:opacity-90 text-white text-sm disabled:opacity-50"
            >
              {actionLoading ? <Loader2 size={14} className="animate-spin" /> : <Key size={14} />}
              Create Token
            </button>
            <button
              type="button"
              onClick={() => { setShowCreate(false); setError('') }}
              className="px-4 py-2 rounded bg-[var(--brand-input-bg)] hover:bg-[var(--brand-input-bg)] text-[var(--brand-text-secondary)] text-sm"
            >
              Cancel
            </button>
          </div>
        </form>
      )}

      {/* Token list */}
      {tokens.length > 0 ? (
        <div className="space-y-2">
          {tokens.map(t => (
            <div key={t.id} className="flex items-center justify-between p-3 bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)]">
              <div className="flex-1 min-w-0">
                <div className="flex items-center gap-2 mb-1">
                  <span className="font-medium text-sm">{t.name}</span>
                  {'owner_username' in t
                    ? <span className="text-xs text-[var(--brand-text-muted)]">Owned by {t.owner_username}</span>
                    : <code className="text-xs text-[var(--brand-text-muted)] font-mono">{t.prefix}...</code>}
                </div>
                {'arrival' in t && t.arrival && <p className="mb-1 text-sm">
                  {t.arrival === 'library' && 'Save to library'}
                  {(t.arrival === 'queue' || t.arrival === 'education') && <SlicerDestination token={t} user={user} />}
                </p>}
                <div className="flex flex-wrap gap-1">
                  {(t.scopes || []).map(s => (
                    <span key={s} className="text-xs px-1.5 py-0.5 rounded bg-[var(--brand-input-bg)] text-[var(--brand-text-secondary)]">{s}</span>
                  ))}
                  {(!t.scopes || t.scopes.length === 0) && (
                    <span className="text-xs text-[var(--brand-text-muted)] italic">Invalid legacy token. Revoke it and create one with permissions.</span>
                  )}
                </div>
                <div className="flex gap-3 mt-1 text-xs text-[var(--brand-text-muted)]">
                  {'expires_at' in t && t.expires_at && (
                    <span className="flex items-center gap-1">
                      <Clock size={10} /> Expires {parseServerDate(t.expires_at).toLocaleDateString()}
                    </span>
                  )}
                  {'last_used_at' in t && t.last_used_at && (
                    <span>Last used {parseServerDate(t.last_used_at).toLocaleDateString()}</span>
                  )}
                </div>
              </div>
              {isAdmin && t.scopes?.length > 0 && !t.scopes.includes('read:cameras') && !t.scopes.includes('submit:slicer') && (
                t.scopes.includes('write:square_setup') || (!('owner_username' in t) && license.hasFeature('products') && !educationMode &&
                  (!t.expires_at || parseServerDate(t.expires_at).getTime() > now))
              ) && <button
                type="button"
                disabled={actionLoading}
                aria-label={`${t.scopes.includes('write:square_setup') ? 'Revoke' : 'Grant'} Square setup for ${t.name}`}
                onClick={() => handleSquareSetup(t.id, !t.scopes.includes('write:square_setup'))}
                className="px-3 py-2 rounded text-sm text-[var(--brand-text-secondary)] hover:bg-[var(--brand-input-bg)] disabled:opacity-50"
              >
                {t.scopes.includes('write:square_setup') ? 'Revoke Square setup' : 'Grant Square setup'}
              </button>}
              {!('owner_username' in t) && <button
                aria-label={`Revoke token ${t.name}`}
                onClick={() => handleRevoke(t.id)}
                className="p-2 rounded hover:bg-red-900/30 text-[var(--brand-text-muted)] hover:text-red-400"
              >
                <Trash2 size={14} />
              </button>}
            </div>
          ))}
        </div>
      ) : !showCreate && (
        <p className="text-sm text-[var(--brand-text-muted)] italic">No API tokens created yet.</p>
      )}
    </div>
  )
}
