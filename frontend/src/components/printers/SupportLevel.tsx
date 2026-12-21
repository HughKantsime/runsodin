import { requestMessage } from '../../i18n/requestError'
import { useTranslation } from '../../contexts/I18nContext'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { isP3C } from '../../utils/shared'
import CheckTarget from '../ui/CheckTarget'
import { getCurrentUser } from '../../permissions'
import { printerSupport } from '../../api/printerSupport'
import { experimentalWarning, isMonitorOnlyType, optInApplies, capabilityCopy, GATED_CAPABILITIES, supportLevelOfPrinter } from '../../utils/supportLevels'

type PrinterSupportFields = { id: number; model?: string | null; machine_type?: string | null; api_type?: string | null; support_level?: unknown; support_source?: string | null; unidentified_rack?: boolean; experimental_actions_enabled?: boolean; experimental_send_jobs?: boolean }

/** "Experimental" badge; nothing for a Supported printer. */
export function SupportLevelBadge({ printer }: { printer: PrinterSupportFields }) {
  const { t } = useTranslation()
  if (!isP3C(printer) && supportLevelOfPrinter(printer) !== 'experimental') return null
  return (
    <span data-testid="support-badge" title={t('support.badge')}
      className="px-1.5 py-0.5 bg-amber-600/20 text-amber-400 text-[10px] rounded-full border border-amber-600/30 font-medium">{t('support.experimental')}</span>
  )
}

function OptInPanel({ printer, capability }: { printer: PrinterSupportFields; capability?: string }) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const principal = getCurrentUser()
  const isSuperadmin = principal?.role === 'admin' && !principal?.group_id
  const sending = capability === 'cc2_sending'
  const enabled = (sending ? printer.experimental_send_jobs : printer.experimental_actions_enabled) === true
  const copy = capability ? capabilityCopy(t)[capability] : null
  const note = copy?.note ?? experimentalWarning(printer.api_type, t)
  const checkboxId = `experimental-${printer.id}-${capability || 'type'}`
  const save = useMutation({
    mutationFn: (next: boolean) => sending
      ? printerSupport.setExperimentalActions(printer.id, next, 'send_jobs')
      : printerSupport.setExperimentalActions(printer.id, next),
    retry: false,
    onSuccess: () => {
      client.invalidateQueries({ queryKey: ['printers'] })
      client.invalidateQueries({ queryKey: ['printer', String(printer.id)] })
    },
  })
  return (
    <div data-testid="experimental-opt-in" className="px-3 md:px-4 py-2 border-t border-[var(--brand-border)] space-y-1">
      <p role="note" className={copy ? "text-xs text-[var(--brand-text-secondary)]" : "text-xs text-amber-400"}>{note}</p>
      <p className="text-xs text-[var(--brand-text-secondary)]">
        {copy ? copy.state(enabled) : enabled ? t('support.all_on') : t('support.all_off')}
      </p>
      {isSuperadmin ? (
        <div className="flex items-center gap-2 min-h-11 text-xs">
          <CheckTarget touch><input id={checkboxId} type="checkbox" className="h-6 w-6 shrink-0" checked={enabled} disabled={save.isPending}
            aria-label={copy ? copy.label : t('support.allow_label')}
            onChange={e => save.mutate(e.target.checked)} /></CheckTarget>
          <label htmlFor={checkboxId} className="flex items-center min-h-11 cursor-pointer">{copy ? copy.label : t('support.allow')}</label>
        </div>
      ) : (
        <p className="text-xs text-[var(--brand-text-muted)]">{t('support.admin')}</p>
      )}
      {save.isError && <p role="alert" className="text-xs text-red-400">{requestMessage(save.error, t)}</p>}
    </div>
  )
}

/** Cards and page headers show whole-type warnings; the page disclosure opts into capability rows. */
export function ExperimentalOptIn({ printer, capabilities = false }: { printer: PrinterSupportFields; capabilities?: boolean }) {
  const { t } = useTranslation()
  if (capabilities) {
    if (supportLevelOfPrinter(printer) !== 'supported' || !optInApplies(printer.api_type)) return null
    return <>{GATED_CAPABILITIES[(printer.api_type ?? '').trim().toLowerCase()]?.map(capability =>
      <OptInPanel key={capability} printer={printer} capability={capability} />)}</>
  }
  if (printer.unidentified_rack) return <p role="note" className="px-3 py-2 text-sm text-amber-400">{t('support.unidentified_rack')}</p>
  if (!isP3C(printer) && supportLevelOfPrinter(printer) !== 'experimental') return null
  if (isP3C(printer)) return <p role="note" className="px-3 py-2 text-sm text-amber-400">{t('support.p3c')}</p>
  if (isMonitorOnlyType(printer.api_type)) {
    return (
      <div data-testid="experimental-monitor-only" className="px-3 md:px-4 py-2 border-t border-[var(--brand-border)] space-y-1">
        <p role="note" className="text-xs text-amber-400">{experimentalWarning(printer.api_type, t)}</p>
        <p className="text-xs text-[var(--brand-text-secondary)]">{t('support.monitor')}</p>
      </div>
    )
  }
  if (printer.api_type === 'elegoo_cc2') {
    return (
      <fieldset className="min-w-0">
        <legend className="px-3 md:px-4 text-sm font-medium">{t('detail.experimental')}</legend>
        <OptInPanel printer={printer} capability="cc2_controls" />
        <OptInPanel printer={printer} capability="cc2_sending" />
      </fieldset>
    )
  }
  return <OptInPanel printer={printer} />
}
