import { useTranslation } from '../../contexts/I18nContext'
import { useEffect, useId, useState } from 'react'
import { offlineAlerts } from '../../api'
import { Button } from '../ui'

export default function OfflineAlertDelay({ editable }: { editable: boolean }) {
  const { t } = useTranslation()
  const readOnlyHintId = useId()
  const [minutes, setMinutes] = useState('')
  const [loaded, setLoaded] = useState(false)
  const [saving, setSaving] = useState(false)
  const [status, setStatus] = useState('')
  useEffect(() => {
    let live = true
    offlineAlerts.get().then(settings => {
      if (live) {
        setMinutes(String(settings.grace_minutes))
        setLoaded(true)
      }
    }).catch(() => { if (live) setStatus(t('alertConfig.could_not_load_the_offline_alert_delay')) })
    return () => { live = false }
  }, [])
  const delay = Number(minutes)
  const valid = Number.isInteger(delay) && delay >= 2 && delay <= 60
  async function save() {
    setSaving(true)
    setStatus('')
    try {
      await offlineAlerts.update(delay)
      setStatus(t('alertConfig.offline_alert_delay_saved'))
    } catch {
      setStatus(t('alertConfig.could_not_save_the_offline_alert_delay'))
    } finally {
      setSaving(false)
    }
  }
  return <div className="mt-3 flex flex-wrap items-end gap-3">
    <label>{t('alertConfig.offline_alert_delay_minutes')}
      <input className="block w-24 rounded border bg-transparent p-2" type="number" min={2} max={60} step={1}
        aria-describedby={editable ? undefined : readOnlyHintId}
        readOnly={!editable} disabled={!loaded || saving} value={minutes} onChange={event => { setMinutes(event.target.value); setStatus('') }} />
    </label>
    {editable
      ? <Button disabled={!valid || !loaded || saving} onClick={save}>{t('alertConfig.save_offline_alert_delay')}</Button>
      : <span id={readOnlyHintId}>{t('support.admin')}</span>}
    {loaded && !valid && <span>{t('alertConfig.enter_a_whole_number_from_2_to')}</span>}
    {status && <span role="status">{status}</span>}
  </div>
}
