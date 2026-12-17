import { useTranslation } from '../../contexts/I18nContext'
import { connectionState } from './printerLabels'
import { useState } from 'react'
import { printers } from '../../api'
import type { MoonrakerDiscoveryPrinter } from '../../api'
import { canDo, getCurrentUser } from '../../permissions'

interface MoonrakerDiscoveryProps {
  onPick: (address: string) => void
}

export default function MoonrakerDiscovery({ onPick }: MoonrakerDiscoveryProps) {
  const { t } = useTranslation()
  const [scanning, setScanning] = useState(false)
  const [results, setResults] = useState<MoonrakerDiscoveryPrinter[] | null>(null)
  const [message, setMessage] = useState<string | null>(null)
  if (getCurrentUser()?.role !== 'admin' || !canDo('printers.add')) return null

  const scan = async () => {
    setScanning(true)
    setResults(null)
    setMessage(null)
    try {
      const response = await printers.discoverMoonraker()
      setResults(response.printers)
      setMessage(response.printers.length === 0 ? response.reason || t('setupPrinter.no_klipper_printers_found') : response.reason)
    } catch {
      setMessage(t('setupPrinter.discovery_failed_try_again_in_a'))
    } finally {
      setScanning(false)
    }
  }

  return (
    <div className="mt-2">
      <button type="button" onClick={scan} disabled={scanning}
        className="px-3 py-1.5 rounded-md border border-[var(--brand-card-border)] text-xs text-[var(--brand-text-secondary)] hover:bg-[var(--brand-card-bg)] disabled:cursor-wait">
        {scanning ? t('setupPrinter.searching_the_network') : t('setupPrinter.find_klipper_printers_on_the_network')}
      </button>
      {message && <p role="status" className="text-xs text-[var(--brand-text-muted)] mt-2">{message}</p>}
      {results && results.length > 0 && (
        <ul className="mt-2 space-y-1">
          {results.map(found => (
            <li key={`${found.ip}:${found.port}`}>
              <button type="button" disabled={found.already_configured || Boolean(found.note)} onClick={() => onPick(found.address)}
                className="w-full text-left px-3 py-2 rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-card-bg)] text-sm disabled:opacity-60">
                <span>{found.name}</span>{' '}
                <span className="font-mono text-xs text-[var(--brand-text-muted)]">{found.address}</span>
                {found.confirmed === true && found.klippy_state && <span className="ml-2 text-xs text-[var(--brand-text-muted)]">{t('setupPrinter.klipper_value', { value: connectionState(found.klippy_state, t) })}</span>}
                {found.confirmed === null && <span className="ml-2 text-xs text-[var(--brand-text-muted)]">{t('setupPrinter.connection_not_checked')}</span>}
                {found.already_configured && <span className="ml-2 text-xs text-[var(--brand-text-muted)]">{t('setupPrinter.already_added')}</span>}
              </button>
              {found.note && <p className="mt-1 text-xs text-[var(--brand-text-secondary)]">{found.note}</p>}
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
