import { useTranslation } from '../../contexts/I18nContext'
import { getCurrentUser } from '../../permissions'
import type { Printer } from '../../types'

export default function RecoveryNote({ printer }: { printer: Pick<Printer, 'id' | 'dispatch_needs_recovery'> }) {
  const { t } = useTranslation()
  if (!printer.dispatch_needs_recovery || getCurrentUser()?.role !== 'admin') return null
  const [beforeLink, afterLink] = t('jobs.unresolved').split('{link}')
  return <p className="text-xs text-[var(--brand-text-secondary)]">{beforeLink}<a className="underline" href={`/printers/${printer.id}#dispatch-recovery`}>{t('jobs.recovery')}</a>{afterLink}</p>
}
