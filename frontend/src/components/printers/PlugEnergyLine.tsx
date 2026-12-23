import { useQuery } from '@tanstack/react-query'
import { getMqttEnergyReport } from '../../api'
import { useTranslation } from '../../contexts/I18nContext'

export default function PlugEnergyLine({ printerId }: { printerId: number }) {
  const { t, formatLocale } = useTranslation()
  const report = useQuery({
    queryKey: ['plug-energy', printerId],
    queryFn: () => getMqttEnergyReport(printerId),
    retry: false, gcTime: 0, refetchInterval: 30000,
  })
  if (report.isError || !report.data?.topic_set) return null
  const { reading } = report.data
  const total = reading?.total_kwh.toLocaleString(formatLocale, { maximumFractionDigits: 6 })
  return <p className="px-3 py-1 text-sm text-[var(--brand-text-secondary)] [overflow-wrap:anywhere]">
    {!reading ? t('plug.energy_missing')
      : reading.power_w == null ? t('plug.energy_total', { total })
      : t('plug.energy_total_power', { total, power: reading.power_w.toLocaleString(formatLocale) })}
  </p>
}
