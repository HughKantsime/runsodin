import { useTranslation } from '../../contexts/I18nContext'
import { useQuery } from '@tanstack/react-query'
import { filamentCheck, type FilamentSlotStatus } from '../../api/filamentCheck'


export default function FilamentCheckPanel({ jobId, printerId }: { jobId: number; printerId: number }) {
  const { t } = useTranslation()
  const STATUS_LABEL: Record<FilamentSlotStatus, string> = { enough: t('jobMapping.ok'), short: t('jobMapping.short'), unknown: t('jobMapping.not_checked') }
  const query = useQuery({
    queryKey: ['filament-check', jobId, printerId],
    queryFn: () => filamentCheck.get(jobId, printerId),
    retry: false,
    staleTime: 0,
  })
  if (query.isLoading) return <p role="status" className="text-xs">{t('jobMapping.checking_filament')}</p>
  if (query.isError) return <p role="status" className="text-xs">{t('jobMapping.unavailable')}</p>
  const check = query.data
  if (!check || check.overall === 'off') return null
  const heading = check.overall === 'short'
    ? (check.would_hold ? t('jobMapping.refused') : t('jobMapping.warning'))
    : check.overall === 'enough' ? t('jobMapping.filament_looks_sufficient') : t('jobMapping.filament_could_not_be_fully')
  return <section role="status" aria-label={t('jobs.filament')} className="space-y-1 text-sm break-words border border-[var(--brand-card-border)] rounded p-3 mt-2">
    <strong>{heading}</strong>
    {check.slots.length > 0 && <ul className="text-xs space-y-1">
      {check.slots.map((slot, index) => <li key={`${slot.slot ?? 'none'}-${index}`} data-status={slot.status}>
        <span className="font-medium">{STATUS_LABEL[slot.status]}:</span> {slot.message}
      </li>)}
    </ul>}
  </section>
}
