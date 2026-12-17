import { useTranslation } from '../../contexts/I18nContext'
import { nozzleType } from './printerLabels'
import PrinterNumber from '../ui/PrinterNumber'
import PageState from '../ui/PageState'
import { useState, useEffect, useRef, type FormEvent } from 'react'
import { X } from 'lucide-react'
import { canDo } from '../../permissions'
import { printerTelemetry } from '../../api'
import type { NozzleLifecycle } from '../../types'
import { parseServerDate } from '../../utils/shared'

interface NozzleStatusCardProps {
  printerId: number
  onClose?: () => void
}

interface InstallForm {
  nozzle_type: string
  nozzle_diameter: number
  notes: string
}

export default function NozzleStatusCard({ printerId, onClose }: NozzleStatusCardProps) {
  const { t, formatLocale } = useTranslation()
  const [current, setCurrent] = useState<NozzleLifecycle | null>(null)
  const [history, setHistory] = useState<NozzleLifecycle[]>([])
  const [showHistory, setShowHistory] = useState(false)
  const [showInstall, setShowInstall] = useState(false)
  const [installForm, setInstallForm] = useState<InstallForm>({ nozzle_type: 'hardened_steel', nozzle_diameter: 0.4, notes: '' })
  const [error, setError] = useState<string | null>(null)
  const [loadFailed, setLoadFailed] = useState(false)
  const [pending, setPending] = useState(false)
  const mutationPending = useRef(false)
  const generation = useRef(0)
  const canManage = canDo('printers.edit')
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    generation.current += 1
    setCurrent(null)
    setHistory([])
    setShowHistory(false)
    setShowInstall(false)
    setInstallForm({ nozzle_type: 'hardened_steel', nozzle_diameter: 0.4, notes: '' })
    loadNozzle()
    return () => { generation.current += 1 }
  }, [printerId])

  const loadNozzle = async () => {
    const requestGeneration = generation.current
    setLoading(true)
    setLoadFailed(false)
    setError(null)
    try {
      const n = await printerTelemetry.nozzle(printerId)
      if (requestGeneration !== generation.current) return
      setCurrent(n)
    } catch {
      if (requestGeneration !== generation.current) return
      setLoadFailed(true)
      setError(t('setupPrinter.could_not_load_nozzle_please_try'))
    } finally {
      if (requestGeneration === generation.current) setLoading(false)
    }
  }

  const loadHistory = async () => {
    const requestGeneration = generation.current
    setError(null)
    try {
      const h = await printerTelemetry.nozzleHistory(printerId)
      if (requestGeneration !== generation.current) return
      setHistory(h || [])
      setShowHistory(true)
    } catch {
      if (requestGeneration !== generation.current) return
      setError(t('setupPrinter.could_not_load_nozzle_history_please'))
    }
  }

  const handleInstall = async (e: FormEvent) => {
    e.preventDefault()
    if (!canManage || mutationPending.current) return
    const requestGeneration = generation.current
    mutationPending.current = true
    setPending(true)
    setError(null)
    try {
      await printerTelemetry.installNozzle(printerId, installForm)
      if (requestGeneration !== generation.current) return
      setShowInstall(false)
      setInstallForm({ nozzle_type: 'hardened_steel', nozzle_diameter: 0.4, notes: '' })
      await loadNozzle()
    } catch {
      if (requestGeneration !== generation.current) return
      setError(t('setupPrinter.could_not_install_nozzle_please_try'))
    } finally {
      mutationPending.current = false
      setPending(false)
    }
  }

  const handleRetire = async () => {
    if (!canManage || mutationPending.current || !current || !confirm(t('setupPrinter.retire_this_nozzle'))) return
    const requestGeneration = generation.current
    mutationPending.current = true
    setPending(true)
    setError(null)
    try {
      await printerTelemetry.retireNozzle(printerId, current.id)
      if (requestGeneration !== generation.current) return
      await loadNozzle()
    } catch {
      if (requestGeneration !== generation.current) return
      setError(t('setupPrinter.could_not_retire_nozzle_please_try'))
    } finally {
      mutationPending.current = false
      setPending(false)
    }
  }

  const formatDate = (d: string | null) => d ? parseServerDate(d).toLocaleDateString(formatLocale) : t('common.unknown')

  return (
    <div className="rounded-md p-4" style={{ backgroundColor: 'var(--brand-card-bg)', border: '1px solid var(--brand-sidebar-border)' }}>
      <div className="flex items-center justify-between mb-3">
        <h4 className="text-sm font-semibold" style={{ color: 'var(--brand-text-primary)' }}>{t('setupPrinter.nozzle_lifecycle')}</h4>
        <div className="flex items-center gap-2">
          {onClose && (
            <button aria-label={t('setupPrinter.close_nozzle_status')} onClick={onClose} className="text-[var(--brand-text-muted)] hover:text-[var(--brand-text-primary)] text-xs"><X size={12} /></button>
          )}
        </div>
      </div>

      {error && <p role="alert" className="text-sm text-red-400">{error}</p>}
      {loading ? (
        <PageState kind="loading" className="text-center py-4 text-[var(--brand-text-muted)] text-sm">{t('common.loading')}</PageState>
      ) : loadFailed ? (
        <button onClick={loadNozzle}>{t('common.retry')}</button>
      ) : current ? (
        <div className="space-y-3">
          <div className="grid grid-cols-2 gap-3 text-sm">
            <div>
              <span className="text-[var(--brand-text-muted)] text-xs">{t('common.type')}</span>
              <div style={{ color: 'var(--brand-text-primary)' }}>{current.nozzle_type ? nozzleType(current.nozzle_type, t) : t('common.unknown')}</div>
            </div>
            <div>
              <span className="text-[var(--brand-text-muted)] text-xs">{t('spoolTag.diameter')}</span>
              <div className="font-mono" style={{ color: 'var(--brand-text-primary)' }}>{current.nozzle_diameter ? `${current.nozzle_diameter}mm` : t('common.unknown')}</div>
            </div>
            <div>
              <span className="text-[var(--brand-text-muted)] text-xs">{t('analytics.print_hours')}</span>
              <div className="font-mono" style={{ color: 'var(--brand-text-primary)' }}>{current.print_hours_accumulated == null ? t('common.unknown') : t('library.hours', { value: current.print_hours_accumulated.toFixed(1) })}</div>
            </div>
            <div>
              <span className="text-[var(--brand-text-muted)] text-xs">{t('setupPrinter.print_count')}</span>
              <div className="font-mono" style={{ color: 'var(--brand-text-primary)' }}>{current.print_count ?? t('common.unknown')}</div>
            </div>
            <div>
              <span className="text-[var(--brand-text-muted)] text-xs">{t('setupPrinter.installed')}</span>
              <div style={{ color: 'var(--brand-text-primary)' }}>{formatDate(current.installed_at)}</div>
            </div>
          </div>
          <div className="flex gap-2 pt-1">
            {canManage && <button disabled={pending} onClick={handleRetire} className="px-3 py-1 bg-red-600/20 text-red-400 rounded-md text-xs hover:bg-red-600/30">
              {t('setupPrinter.retire')}
            </button>}
            {canManage && <button disabled={pending} onClick={() => setShowInstall(true)} className="px-3 py-1 bg-[var(--brand-primary)]/20 text-[var(--brand-primary)] rounded-md text-xs hover:bg-[var(--brand-primary)]/30">
              {t('setupPrinter.replace')}
            </button>}
            <button onClick={loadHistory} className="px-3 py-1 bg-[var(--brand-card-border)] text-[var(--brand-text-secondary)] rounded-md text-xs hover:bg-[var(--brand-card-bg)]">
              {t('maintenance.history')}
            </button>
          </div>
        </div>
      ) : (
        <div className="text-center py-4">
          <p className="text-[var(--brand-text-muted)] text-sm mb-2">{t('setupPrinter.no_nozzle_tracked')}</p>
          {canManage && <button disabled={pending} onClick={() => setShowInstall(true)} className="px-3 py-1 bg-[var(--brand-primary)] text-white rounded-md text-xs hover:bg-[var(--brand-primary-hover)]">
            {t('setupPrinter.track_nozzle')}
          </button>}
        </div>
      )}

      {/* Install modal */}
      {showInstall && canManage && (
        <div className="mt-3 pt-3 border-t border-[var(--brand-card-border)]">
          <form onSubmit={handleInstall} className="space-y-2">
            <div className="grid grid-cols-2 gap-2">
              <div>
                <label className="text-xs text-[var(--brand-text-muted)]">{t('common.type')}</label>
                <select value={installForm.nozzle_type} onChange={e => setInstallForm(f => ({ ...f, nozzle_type: e.target.value }))}
                  className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-2 py-1 text-sm" style={{ color: 'var(--brand-text-primary)' }}>
                  <option value="hardened_steel">{t('setupPrinter.hardened_steel')}</option>
                  <option value="stainless_steel">{t('setupPrinter.stainless_steel')}</option>
                  <option value="brass">{t('setupPrinter.brass')}</option>
                  <option value="copper">{t('setupPrinter.copper_alloy')}</option>
                  <option value="ruby">{t('setupPrinter.ruby')}</option>
                </select>
              </div>
              <div>
                <label className="text-xs text-[var(--brand-text-muted)]">{t('filamentForm.diameter')}</label>
                <select value={installForm.nozzle_diameter} onChange={e => setInstallForm(f => ({ ...f, nozzle_diameter: parseFloat(e.target.value) }))}
                  className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-2 py-1 text-sm" style={{ color: 'var(--brand-text-primary)' }}>
                  <option value={0.2}>0.2</option>
                  <option value={0.4}>0.4</option>
                  <option value={0.6}>0.6</option>
                  <option value={0.8}>0.8</option>
                </select>
              </div>
            </div>
            <input type="text" placeholder={t('spoolForm.notes')} value={installForm.notes}
              onChange={e => setInstallForm(f => ({ ...f, notes: e.target.value }))}
              className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-2 py-1 text-sm" style={{ color: 'var(--brand-text-primary)' }} />
            <div className="flex gap-2">
              <button disabled={pending} type="submit" className="px-3 py-1 bg-[var(--brand-primary)] text-white rounded-md text-xs hover:bg-[var(--brand-primary-hover)]">{t('setupPrinter.install')}</button>
              <button disabled={pending} type="button" onClick={() => setShowInstall(false)} className="px-3 py-1 bg-[var(--brand-card-border)] text-[var(--brand-text-secondary)] rounded-md text-xs hover:bg-[var(--brand-card-bg)]">{t('common.cancel')}</button>
            </div>
          </form>
        </div>
      )}

      {/* History */}
      {showHistory && history.length > 0 && (
        <div className="mt-3 pt-3 border-t border-[var(--brand-card-border)]">
          <div className="flex items-center justify-between mb-2">
            <span className="text-xs font-semibold text-[var(--brand-text-secondary)]">{t('setupPrinter.nozzle_history')}</span>
            <button aria-label={t('setupPrinter.close_nozzle_history')} onClick={() => setShowHistory(false)} className="text-[var(--brand-text-muted)] hover:text-[var(--brand-text-primary)] text-xs"><X size={12} /></button>
          </div>
          <div className="space-y-1 max-h-40 overflow-y-auto">
            {history.map(n => (
              <div key={n.id} className="flex justify-between text-xs py-1 border-b border-[var(--brand-card-border)]">
                <PrinterNumber as="span" style={{ color: 'var(--brand-text-primary)' }}>
                  {n.nozzle_type ? nozzleType(n.nozzle_type, t) : '?'} {n.nozzle_diameter}mm
                </PrinterNumber>
                <PrinterNumber as="span" className="text-[var(--brand-text-muted)]">
                  {n.print_hours_accumulated == null ? t('setupPrinter.unknown_hours') : t('library.hours', { value: n.print_hours_accumulated.toFixed(1) })} / {n.print_count == null ? t('setupPrinter.unknown_print_count') : t('setupPrinter.count_prints', { count: n.print_count })}
                </PrinterNumber>
                <span className="text-[var(--brand-text-muted)]">
                  {n.removed_at ? t('setupPrinter.time_to_value', { time: formatDate(n.installed_at), value: formatDate(n.removed_at) }) : t('setupPrinter.time_to_active', { time: formatDate(n.installed_at) })}
                </span>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}
