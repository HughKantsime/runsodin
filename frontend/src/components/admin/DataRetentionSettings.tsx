import { useTranslation } from '../../contexts/I18nContext'
import Button from '../ui/Button'
import PageState from '../ui/PageState'
import { useState, useEffect, useRef } from 'react'
import { Clock, Save, Loader2, Trash2, AlertTriangle } from 'lucide-react'
import { retention } from '../../api'

export default function DataRetentionSettings() {
  const { t } = useTranslation()
  const FIELDS = [
    { key: 'completed_jobs_days', label: t('library.completed_jobs'), desc: t('dataRetention.0_keep_forever') },
    { key: 'audit_logs_days', label: t('auditLogs.audit_logs'), desc: t('dataRetention.expired_events_leave_authenticated_checkpoints_licensed_audit') },
    { key: 'timelapses_days', label: t('nav.timelapses'), desc: t('tl.default_days') },
    { key: 'alert_history_days', label: t('dataRetention.alert_history'), desc: t('dataRetention.default_90_days') },
  ]
  const cleanupLabel = (key: string) => key === 'timelapses' && t.locale !== 'en' ? t('nav.timelapses') : key
  const [config, setConfig] = useState({})
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [cleaning, setCleaning] = useState(false)
  const [error, setError] = useState('')
  const [success, setSuccess] = useState('')
  const [cleanResult, setCleanResult] = useState<{ deleted: Record<string, number>; refused: Record<string, string>; partial: boolean } | null>(null)

  const [loadAttempt, setLoadAttempt] = useState(0)
  const [persisted, setPersisted] = useState(null)
  const [uncertain, setUncertain] = useState(false)
  const operation = useRef(false)
  const mounted = useRef(false)
  const validPolicy = (data) => data && FIELDS.every(({ key }) =>
    typeof data[key] === 'number' && Number.isSafeInteger(data[key]) && data[key] >= 0)
  const draftFor = (data) => Object.fromEntries(FIELDS.map(({ key }) => [key, String(data[key])]))
  const numericDraft = () => {
    if (!FIELDS.every(({ key }) => /^\d+$/.test(config[key] ?? '') && Number.isSafeInteger(Number(config[key])))) return null
    return Object.fromEntries(FIELDS.map(({ key }) => [key, Number(config[key])]))
  }
  const draft = numericDraft()
  const dirty = !persisted || !draft || FIELDS.some(({ key }) => draft[key] !== persisted[key])

  useEffect(() => {
    let active = true
    mounted.current = true
    setLoading(true)
    setError('')
    retention.get().then(data => {
      if (!active) return
      if (!validPolicy(data)) throw new Error(t('ipAllowlist.invalid_configuration'))
      setPersisted(data)
      setConfig(draftFor(data))
      setUncertain(false)
      setLoading(false)
    }).catch(() => {
      if (!active) return
      setPersisted(null)
      setError(t('dataRetention.unable_to_load_data_retention_configuration'))
      setLoading(false)
    })
    return () => { active = false; mounted.current = false }
  }, [loadAttempt])

  const handleSave = async () => {
    if (operation.current || !persisted) return
    const values = numericDraft()
    if (!values) { setError(t('dataRetention.enter_a_nonnegative_whole_number_within_the')); return }
    operation.current = true
    setSaving(true)
    setError('')
    setSuccess('')
    setCleanResult(null)
    try {
      const data = await retention.set(values)
      if (!mounted.current) return
      if (!validPolicy(data) || FIELDS.some(({ key }) => data[key] !== values[key])) throw new Error(t('dataRetention.unable_to_verify_saved_retention_policy'))
      setPersisted(data)
      setConfig(draftFor(data))
      setUncertain(false)
      setSuccess(t('dataRetention.retention_policy_saved'))
    } catch (err) {
      if (mounted.current) { setError(err.message || t('dataRetention.unable_to_save_retention_policy')); setUncertain(true) }
    } finally {
      operation.current = false
      if (mounted.current) setSaving(false)
    }
  }

  const handleCleanup = async () => {
    if (operation.current || !persisted || dirty || uncertain) return
    operation.current = true
    const observed = { ...persisted }
    setCleaning(true)
    setError('')
    setCleanResult(null)
    try {
      const periods = FIELDS.map(({ key, label }) => t('dataRetention.label_count_days', { label, count: observed[key] })).join(', ')
      if (!confirm(t('dataRetention.run_data_cleanup_now_this_permanently_deletes', { periods }))) return
      if (!mounted.current || uncertain || !validPolicy(observed) || dirty) return
      const result: any = await retention.runCleanup()
      if (!mounted.current) return
      if (!result?.deleted || typeof result.deleted !== 'object' || Array.isArray(result.deleted) || !Object.values(result.deleted).every(value => typeof value === 'number' && Number.isSafeInteger(value) && value >= 0)) throw new Error(t('dataRetention.unable_to_verify_cleanup_result'))
      const refused = result.refused ?? {}
      if (typeof refused !== 'object' || Array.isArray(refused)) throw new Error(t('dataRetention.unable_to_verify_cleanup_result'))
      const refusedReasons: Record<string, string> = Object.fromEntries(Object.entries(refused).map(([k, v]: [string, any]) => [k, typeof v?.reason === 'string' ? v.reason : t('dataRetention.refused')]))
      const partial = !['ok', 'complete'].includes(result.status) || Object.keys(refusedReasons).length > 0
      setCleanResult({ deleted: result.deleted, refused: refusedReasons, partial })
    } catch (err) {
      if (mounted.current) setError(err.message || t('dataRetention.unable_to_verify_data_cleanup'))
    } finally {
      operation.current = false
      if (mounted.current) setCleaning(false)
    }
  }

  if (loading) return <p role="status">{t('dataRetention.loading_data_retention')}</p>
  if (!persisted) return <div><p role="alert">{error}</p><Button variant="secondary" onClick={() => setLoadAttempt(value => value + 1)}>{t('dataRetention.retry_loading_data_retention')}</Button></div>

  return (
    <div>
      <div className="flex items-center gap-3 mb-4">
        <Clock size={20} className="text-[var(--brand-primary)]" />
        <h3 className="text-lg font-semibold">{t('dataRetention.data_retention')}</h3>
      </div>
      <p className="text-sm text-[var(--brand-text-secondary)] mb-4">{t('dataRetention.configure_how_long_data_is_kept_nothing')}</p>

      {error && (
        <PageState kind="error" role="alert" className="mb-3 p-3 bg-red-900/30 border border-red-700 rounded-md flex items-center gap-2 text-sm text-red-400">
          <AlertTriangle size={16} /> {error}
        </PageState>
      )}
      {success && (
        <div role="status" className="mb-3 p-3 bg-green-900/30 border border-green-700 rounded-md text-sm text-green-400">{success}</div>
      )}

      <fieldset disabled={saving || cleaning} className="space-y-3 mb-4">
        {FIELDS.map(f => (
          <div key={f.key} className={t.locale === 'en' ? 'flex items-center gap-3' : 'flex flex-wrap items-center gap-3'}>
            <label htmlFor={`retention-${f.key}`} className="w-40 text-sm text-[var(--brand-text-secondary)]">{f.label}</label>
            <input id={`retention-${f.key}`} type="number" min="0" step="1" className="w-24 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded px-3 py-1.5 text-sm"
              value={config[f.key] ?? ''} placeholder="0"
              onChange={e => { if (!operation.current) { setConfig(prev => ({ ...prev, [f.key]: e.target.value })); setSuccess(''); setCleanResult(null) } }} />
            <span className="text-xs text-[var(--brand-text-muted)]">{t('dataRetention.days')}</span>
            <span className="text-xs text-[var(--brand-text-muted)]">{f.desc}</span>
          </div>
        ))}
      </fieldset>

      {dirty && <p>{t('dataRetention.save_policy_changes_before_running_cleanup')}</p>}
      {uncertain && <p role="status">{t('dataRetention.save_outcome_is_uncertain_save_again_or')}</p>}
      {uncertain && <Button variant="secondary" disabled={saving || cleaning} onClick={() => setLoadAttempt(value => value + 1)}>{t('dataRetention.reload_saved_policy')}</Button>}
      <div className={t.locale === 'en' ? 'flex gap-3' : 'flex flex-wrap gap-3'}>
        <button onClick={handleSave} disabled={saving || cleaning}
          className="flex items-center gap-2 px-4 py-2 rounded bg-[var(--brand-primary)] hover:bg-[var(--brand-primary)] text-white text-sm disabled:opacity-50">
          {saving ? <Loader2 size={14} className="animate-spin" /> : <Save size={14} />}
          {t('dataRetention.save_policy')}
        </button>
        <button onClick={handleCleanup} disabled={saving || cleaning || dirty || uncertain}
          className="flex items-center gap-2 px-4 py-2 rounded bg-orange-600/20 hover:bg-orange-600/30 text-orange-400 text-sm border border-orange-700 disabled:opacity-50">
          {cleaning ? <Loader2 size={14} className="animate-spin" /> : <Trash2 size={14} />}
          {t('dataRetention.run_cleanup_now')}
        </button>
      </div>

      {cleanResult && (
        <div role="status" className="mt-3 p-3 bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] text-sm">
          <p className="text-[var(--brand-text-secondary)] font-medium mb-1">{cleanResult.partial ? t('dataRetention.cleanup_partially_applied') : t('dataRetention.cleanup_complete')}</p>
          {Object.entries(cleanResult.deleted).map(([k, v]) => (
            <p key={k} className="text-[var(--brand-text-secondary)] text-xs">{t('dataRetention.key_count_records_deleted', { key: cleanupLabel(k), count: v })}</p>
          ))}
          {Object.entries(cleanResult.refused).map(([k, reason]) => (
            <p key={k} className="text-orange-400 text-xs">{t('dataRetention.key_not_applied_cleanup_refused_reason_this', {
              key: cleanupLabel(k),
              reason: k === 'timelapses' && reason === 'lifetime_retirement_pending' ? t('tl.retirement_pending') : reason,
            })}</p>
          ))}
        </div>
      )}
    </div>
  )
}
