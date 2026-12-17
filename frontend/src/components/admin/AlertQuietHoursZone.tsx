import { useTranslation } from '../../contexts/I18nContext'
import { useEffect, useState } from 'react'
import { fetchAPI } from '../../api/client'
import { Button, Card } from '../ui'

interface ZoneProps {
  zone: string
  confirmed: boolean
  confirm: () => void
  pending?: boolean
  saving?: boolean
}

export function AlertQuietHoursZone({ zone, confirmed, confirm, pending, saving }: ZoneProps) {
  const { t } = useTranslation()
  return <div className="text-sm space-y-1">
    <p>{pending ? t('alertConfig.save_settings_to_use_zone_for_alert', { zone }) : t('alertConfig.alert_quiet_hours_use_value', { value: confirmed ? zone : 'UTC' })}</p>
    {!confirmed && <>
      <p>{t('alertConfig.these_hours_are_still_read_as_utc', { zone })}</p>
      <Button type="button" variant="tertiary" size="sm" className="min-h-11 max-w-full whitespace-normal" disabled={saving} onClick={confirm}>
        {t('alertConfig.confirm_time_zone_zone', { zone })}
      </Button>
    </>}
  </div>
}

interface QuietHours {
  enabled: boolean
  start: string
  end: string
  digest: boolean
  critical_override: boolean
  timezone_confirmed: boolean
  local_timezone: string
}

export function FarmAlertQuietHours() {
  const { t } = useTranslation()
  const [hours, setHours] = useState<QuietHours | null>(null)
  const [draft, setDraft] = useState<Partial<QuietHours>>({})
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  useEffect(() => {
    let active = true
    fetchAPI<QuietHours>('/config/quiet-hours').then(data => {
      if (active) setHours(data)
    }).catch(() => { if (active) setError(t('alertConfig.could_not_load_alert_quiet_hours')) })
    return () => { active = false }
  }, [])

  const save = async (changes: Partial<QuietHours>) => {
    setSaving(true)
    setError('')
    try {
      await fetchAPI('/config/quiet-hours', {
        method: 'PUT', body: JSON.stringify(changes),
      })
      setHours(await fetchAPI<QuietHours>('/config/quiet-hours'))
      if (!changes.timezone_confirmed) setDraft({})
    } catch {
      setError(t('alertConfig.could_not_save_quiet_hours_check_the'))
    } finally {
      setSaving(false)
    }
  }
  const values = { ...hours, ...draft }
  const validWindow = values.start && values.end && values.start !== values.end
  const saveDraft = () => {
    const changes = { ...draft }
    if (!values.enabled && !validWindow) {
      delete changes.start
      delete changes.end
    }
    return save(changes)
  }
  const edit = (change: Partial<QuietHours>) => setDraft(previous => ({ ...previous, ...change }))
  return <Card padding="lg" className="mb-4 md:mb-6 space-y-2">
    <h2 className="text-lg font-display font-semibold">{t('alertConfig.farm_alert_quiet_hours')}</h2>
    {error && <p role="alert">{error}</p>}
    {hours && <fieldset disabled={saving} className="min-w-0 space-y-3">
      <label className="flex min-h-11 items-center gap-2"><input type="checkbox" checked={values.enabled} onChange={e => edit({ enabled: e.target.checked })} /> {t('alertConfig.enable_farm_alert_quiet_hours')}</label>
      {values.enabled && <>
        <div className="flex flex-wrap gap-4">
          <label>{t('jobTime.start')} <input className="min-h-11 max-w-full" type="time" value={values.start} onChange={e => edit({ start: e.target.value })} /></label>
          <label>{t('jobTime.end')} <input className="min-h-11 max-w-full" type="time" value={values.end} onChange={e => edit({ end: e.target.value })} /></label>
        </div>
        <AlertQuietHoursZone zone={hours.local_timezone} confirmed={hours.timezone_confirmed}
          confirm={() => save({ timezone_confirmed: true })} saving={saving} />
        <label className="flex min-h-11 items-center gap-2"><input type="checkbox" checked={values.digest ?? true} onChange={e => edit({ digest: e.target.checked })} /> {t('alertConfig.send_a_digest_when_quiet_hours_end')}</label>
        <label className="flex min-h-11 items-center gap-2"><input type="checkbox" checked={values.critical_override ?? false} onChange={e => edit({ critical_override: e.target.checked })} /> {t('alertConfig.critical_alerts_ignore_quiet_hours')}</label>
      </>}
      <Button type="button" className="min-h-11" disabled={!Object.keys(draft).length || (values.enabled && !validWindow)}
        onClick={saveDraft}>{t('alertConfig.save_quiet_hours')}</Button>
    </fieldset>}
  </Card>
}
