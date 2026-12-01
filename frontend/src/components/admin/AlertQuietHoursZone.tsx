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
  return <div className="text-sm space-y-1">
    <p>{pending ? `Save settings to use ${zone} for alert quiet hours.` : `Alert quiet hours use ${confirmed ? zone : 'UTC'}.`}</p>
    {!confirmed && <>
      <p>These hours are still read as UTC. Confirm your time zone to apply them in local time. After confirmation, these hours will use {zone}.</p>
      <Button type="button" variant="tertiary" size="sm" className="min-h-11 max-w-full whitespace-normal" disabled={saving} onClick={confirm}>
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
    <h2 className="text-lg font-display font-semibold">Farm alert quiet hours</h2>
    {error && <p role="alert">{error}</p>}
    {hours && <fieldset disabled={saving} className="min-w-0 space-y-3">
      <label className="flex min-h-11 items-center gap-2"><input type="checkbox" checked={values.enabled} onChange={e => edit({ enabled: e.target.checked })} /> Enable farm alert quiet hours</label>
      {values.enabled && <>
        <div className="flex flex-wrap gap-4">
          <label>Start <input className="min-h-11 max-w-full" type="time" value={values.start} onChange={e => edit({ start: e.target.value })} /></label>
          <label>End <input className="min-h-11 max-w-full" type="time" value={values.end} onChange={e => edit({ end: e.target.value })} /></label>
        </div>
        <AlertQuietHoursZone zone={hours.local_timezone} confirmed={hours.timezone_confirmed}
          confirm={() => save({ timezone_confirmed: true })} saving={saving} />
        <label className="flex min-h-11 items-center gap-2"><input type="checkbox" checked={values.digest ?? true} onChange={e => edit({ digest: e.target.checked })} /> Send a digest when quiet hours end</label>
        <label className="flex min-h-11 items-center gap-2"><input type="checkbox" checked={values.critical_override ?? false} onChange={e => edit({ critical_override: e.target.checked })} /> Critical alerts ignore quiet hours</label>
      </>}
      <Button type="button" className="min-h-11" disabled={!Object.keys(draft).length || (values.enabled && !validWindow)}
        onClick={saveDraft}>Save quiet hours</Button>
    </fieldset>}
  </Card>
}
