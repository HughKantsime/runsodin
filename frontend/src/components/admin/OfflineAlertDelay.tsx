import { useEffect, useId, useState } from 'react'
import { offlineAlerts } from '../../api'
import { Button } from '../ui'

export default function OfflineAlertDelay({ editable }: { editable: boolean }) {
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
    }).catch(() => { if (live) setStatus('Could not load the offline alert delay.') })
    return () => { live = false }
  }, [])
  const delay = Number(minutes)
  const valid = Number.isInteger(delay) && delay >= 2 && delay <= 60
  async function save() {
    setSaving(true)
    setStatus('')
    try {
      await offlineAlerts.update(delay)
      setStatus('Offline alert delay saved.')
    } catch {
      setStatus('Could not save the offline alert delay.')
    } finally {
      setSaving(false)
    }
  }
  return <div className="mt-3 flex flex-wrap items-end gap-3">
    <label>Offline alert delay (minutes)
      <input className="block w-24 rounded border bg-transparent p-2" type="number" min={2} max={60} step={1}
        aria-describedby={editable ? undefined : readOnlyHintId}
        readOnly={!editable} disabled={!loaded || saving} value={minutes} onChange={event => { setMinutes(event.target.value); setStatus('') }} />
    </label>
    {editable
      ? <Button disabled={!valid || !loaded || saving} onClick={save}>Save offline alert delay</Button>
      : <span id={readOnlyHintId}>Only a platform administrator can change this.</span>}
    {loaded && !valid && <span>Enter a whole number from 2 to 60.</span>}
    {status && <span role="status">{status}</span>}
  </div>
}
