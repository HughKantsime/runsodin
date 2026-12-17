import { useTranslation } from '../../contexts/I18nContext'
import { useEffect, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Globe } from 'lucide-react'
import toast from 'react-hot-toast'
import { config as configApi } from '../../api'
import { Button } from '../ui'
import { browserTimeZone, timeZoneChoices } from '../../utils/farmTime'

/** Settings > General: the one time zone the farm's "today" is counted in. With none saved the
 *  browser's zone is offered, unsaved; nothing is stored until the admin presses the button. */
export default function FarmTimeZoneSetting({ config }: { config?: Record<string, unknown> }) {
  const { t } = useTranslation()
  const SOURCES: Record<string, string> = {
    quiet_hours: t('farmConfig.the_quiet_hours_time_zone'),
    server: t('farmConfig.the_server_s_tz_setting'),
    utc: t('farmConfig.utc_because_nothing_else_is_set'),
  }
  const queryClient = useQueryClient()
  const saved = (config?.farm_timezone as string | null | undefined) || ''
  const effective = config?.farm_timezone_effective as { zone?: string; source?: string } | undefined
  const [zone, setZone] = useState('')
  useEffect(() => { if (config) setZone(saved || browserTimeZone()) }, [config, saved])
  const save = useMutation({
    mutationFn: (value: string) => configApi.update({ farm_timezone: value }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['config'] })
      queryClient.invalidateQueries({ queryKey: ['stats'] })
      queryClient.invalidateQueries({ queryKey: ['energy-tariff'] })
      queryClient.invalidateQueries({ queryKey: ['job-cost'] })
      toast.success(t('farmConfig.farm_time_zone_saved'))
    },
    onError: (err: any) => toast.error(t('general.save_failed_error', { error: err?.message || t('common.unknown_error') })),
  })
  const source = effective?.source && (Object.prototype.hasOwnProperty.call(SOURCES, effective.source) ? SOURCES[effective.source] : effective.source)
  if (!config) return null
  return (
    <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4 md:p-6 mb-4 md:mb-6">
      <div className="flex items-center gap-2 md:gap-3 mb-4">
        <Globe size={18} className="text-[var(--brand-primary)]" />
        <h2 id="settings-farm-timezone" className="text-lg md:text-xl font-display font-semibold scroll-mt-4">{t('general.farm_time_zone')}</h2>
      </div>
      <label htmlFor="farm-timezone" className="block text-sm text-[var(--brand-text-secondary)] mb-2">
        {t('farmConfig.farm_time_zone_used_for_today_daily')}
      </label>
      <div className="flex flex-wrap items-center gap-3">
        <select id="farm-timezone" value={zone} onChange={e => setZone(e.target.value)}
          className="max-w-md bg-[var(--brand-input-bg)] text-[var(--brand-text-primary)] border border-[var(--brand-card-border)] rounded-md p-2">
          {timeZoneChoices(zone, saved, browserTimeZone()).map(z => <option key={z} value={z}>{z}</option>)}
        </select>
        <Button variant="primary" onClick={() => save.mutate(zone)} disabled={save.isPending || !zone || zone === saved}>
          {saved ? t('farmConfig.save_farm_time_zone') : t('farmConfig.save_to_use_this_for_the_whole')}
        </Button>
      </div>
      <p className="text-xs text-[var(--brand-text-muted)] mt-2" data-testid="farm-timezone-status">
        {saved
          ? t('farmConfig.today_and_daily_totals_start_at_midnight', { zone: saved })
          : t('farmConfig.unsaved_zone', {
            zone, effective: source ? `${effective?.zone || 'UTC'} (${source})` : effective?.zone || 'UTC',
          })}
        {saved && zone !== saved && t('farmConfig.not_saved_yet')}
      </p>
    </div>
  )
}
