import { useEffect, useState } from 'react'
import { useMediaQuery } from '../../hooks/useMediaQuery'
import { fetchAPI } from '../../api/client'
import { Button, Card } from '../ui'

export function usePhoneAlertSettings() {
  return useMediaQuery('(max-width: 639px), (pointer: coarse) and (orientation: landscape) and (max-height: 500px)')
}

interface ZoneProps {
  zone: string
  confirmed: boolean
  confirm: () => void
  pending?: boolean
  saving?: boolean
}

export function AlertQuietHoursZone({ zone, confirmed, confirm, pending, saving }: ZoneProps) {
  return <div className="text-sm space-y-1">
    <p>{pending ? `Save settings to use ${zone} for alert quiet hours.` : `Alert quiet hours use ${confirmed ? zone : 'UTC'}.`}</p>
    {!confirmed && <>
      <p>These hours are still read as UTC. Confirm your time zone to apply them in local time. After confirmation, these hours will use {zone}.</p>
      <Button type="button" variant="tertiary" size="sm" disabled={saving} onClick={confirm}>
        Confirm time zone ({zone})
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
  const [hours, setHours] = useState<QuietHours | null>(null)
  const phone = usePhoneAlertSettings()
  const [draft, setDraft] = useState<Partial<QuietHours>>({})
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  useEffect(() => {
    let active = true
    fetchAPI<QuietHours>('/config/quiet-hours').then(data => {
      if (active) setHours(data)
    }).catch(() => { if (active) setError('Could not load alert quiet hours.') })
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
      setError('Could not save quiet hours. Check the times and try again.')
    } finally {
      setSaving(false)
    }
  }
  const values = { ...hours, ...draft }
  const edit = (change: Partial<QuietHours>) => setDraft(previous => ({ ...previous, ...change }))
  return <Card padding="lg" className="mb-4 md:mb-6 space-y-2">
    <h2 className="text-lg font-display font-semibold">Farm alert quiet hours</h2>
    {error && <p role="alert">{error}</p>}
    {hours && (phone ? <>
      <p>{hours.enabled ? `${hours.start} to ${hours.end} (${hours.timezone_confirmed ? hours.local_timezone : 'UTC'})` : 'Farm alert quiet hours are off.'}</p>
      <p>Digest {hours.digest ? 'on' : 'off'}. Critical alerts {hours.critical_override ? 'ignore' : 'follow'} quiet hours.</p>
    </> : <fieldset disabled={saving} className="space-y-3">
      <label className="block"><input type="checkbox" checked={values.enabled} onChange={e => edit({ enabled: e.target.checked })} /> Enable farm alert quiet hours</label>
      {values.enabled && <>
        <div className="flex flex-wrap gap-4">
          <label>Start <input type="time" value={values.start} onChange={e => edit({ start: e.target.value })} /></label>
          <label>End <input type="time" value={values.end} onChange={e => edit({ end: e.target.value })} /></label>
        </div>
        <AlertQuietHoursZone zone={hours.local_timezone} confirmed={hours.timezone_confirmed}
          confirm={() => save({ timezone_confirmed: true })} saving={saving} />
        <label className="block"><input type="checkbox" checked={values.digest ?? true} onChange={e => edit({ digest: e.target.checked })} /> Send a digest when quiet hours end</label>
        <label className="block"><input type="checkbox" checked={values.critical_override ?? false} onChange={e => edit({ critical_override: e.target.checked })} /> Critical alerts ignore quiet hours</label>
      </>}
      <Button type="button" disabled={!Object.keys(draft).length || (values.enabled && (!values.start || !values.end || values.start === values.end))}
        onClick={() => save(draft)}>Save quiet hours</Button>
    </fieldset>)}
  </Card>
}
