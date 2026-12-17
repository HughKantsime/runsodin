import { requestMessage } from '../../i18n/requestError'
import { useTranslation } from '../../contexts/I18nContext'
import { useState } from 'react'
import { Download } from 'lucide-react'
import toast from 'react-hot-toast'
import { useLicense } from '../../LicenseContext'
import { useMediaQuery } from '../../hooks/useMediaQuery'
import type { InventoryExportFormat } from '../../api/inventory'
import { Button } from '../ui'

const formats: { format: InventoryExportFormat; label: string }[] = [
  { format: 'csv', label: 'CSV' },
  { format: 'json', label: 'JSON' },
]

/**
 * Export of an inventory list as it is filtered on screen. `run` sends the list's own
 * filters; the server decides the rows. Not offered at phone width (device roles).
 */
export default function InventoryExport({ what, run }: {
  what: 'spools' | 'filaments'
  run: (format: InventoryExportFormat) => Promise<void>
}) {
  const { t } = useTranslation()
  const phone = useMediaQuery('(max-width: 639px)')
  const licensed = useLicense().hasFeature('csv_export')
  const [busy, setBusy] = useState<InventoryExportFormat | null>(null)
  if (phone) return null
  if (!licensed) return <p className="text-sm text-[var(--brand-text-muted)]">{t('stock.plan')}</p>

  async function download(format: InventoryExportFormat) {
    setBusy(format)
    try {
      await run(format)
    } catch (error) {
      toast.error((error instanceof Error && requestMessage(error, t)) || t('stock.export_failed'))
    } finally {
      setBusy(null)
    }
  }

  return <div role="group" aria-label={what === 'spools' ? t('stock.export_spools') : t('stock.export_filaments')} className="flex flex-wrap items-center gap-2">
    {formats.map(({ format, label }) => (
      <Button key={format} variant="secondary" size="sm" icon={Download} disabled={busy !== null}
        onClick={() => { void download(format) }}>
        {t('stock.export', { format: label })}
      </Button>
    ))}
  </div>
}
