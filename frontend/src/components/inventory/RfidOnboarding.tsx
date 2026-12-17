import { useTranslation } from '../../contexts/I18nContext'
import { RfidMatchNotice } from './RfidMatchNotice'
import { useQuery } from '@tanstack/react-query'
import { spools } from '../../api/inventory'
import { useOrg } from '../../contexts/OrgContext'

export default function RfidOnboarding() {
  const { t } = useTranslation()
  const { orgId } = useOrg()
  const { data: rolls = [], isLoading, isError, refetch } = useQuery({
    queryKey: ['rfid-onboarding', orgId], queryFn: () => spools.rfidOnboarding(orgId), refetchInterval: 3000,
  })
  return <section aria-label={t('spools.opened')} className="space-y-4">
    <h2 className="text-lg font-semibold">{t('spools.opened')}</h2>
    <p>{t('rfid.guide')}</p>
    <p role="status">{isLoading ? t('rfid.checking') : t('rfid.found', { count: rolls.length })}</p>
    {isError && <p role="alert">{t('rfid.failed')} <button className="underline" onClick={() => refetch()}>{t('common.retry')}</button></p>}
    {!isLoading && !isError && rolls.length === 0 && <p>{t('rfid.empty')}</p>}
    <ul className="space-y-3">
      {rolls.map(roll => <li key={roll.spool_id} className="rounded-lg border border-[var(--border-default)] p-4">
        <span aria-label={t('rfid.recorded')}>✓ </span>
        <strong>{t('spoolTag.spool', { id: roll.spool_id })} · {roll.filament_name} · {roll.color_name || t('rfid.unnamed')}</strong>
        <p>{({ bound: t('rfid.bound'), created: t('rfid.created'), identified: t('rfid.identified'), merged: t('rfid.merged') })[roll.outcome]}{roll.printer_id != null && t('rfid.location', { printer: roll.printer_id, slot: roll.slot })}</p>
        <RfidMatchNotice roll={roll} />
      </li>)}
    </ul>
  </section>
}
