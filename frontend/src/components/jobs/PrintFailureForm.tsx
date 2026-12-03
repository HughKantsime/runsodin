import { useId } from 'react'
import { canDo, getCurrentUser } from '../../permissions'
import { Button, Select, Textarea } from '../ui'

const reasons = [
  ['no_filament', 'No filament fed / printed air'],
  ['filament_supply', 'Filament ran out or tangled'],
  ['first_layer', 'First layer did not stick'],
  ['came_loose', 'Print came loose or spaghetti'],
  ['under_extrusion', 'Nozzle clog or under-extrusion'],
  ['printer_fault', 'Printer fault or error code'],
  ['power_connection', 'Power or connection loss'],
  ['other', 'Other'],
]

export function canCorrectPrint() {
  const user = getCurrentUser()
  return !!user && (user.role === 'admin' && !user.group_id ||
    ['operator', 'admin'].includes(user.role) && canDo('jobs.edit'))
}

type Props = {
  reason: string; setReason: (value: string) => void
  note: string; setNote: (value: string) => void
  pending: boolean; error: string; submitLabel: string
  onSave: () => void; onCancel: () => void
}

export default function PrintFailureForm({ reason, setReason, note, setNote, pending, error, submitLabel, onSave, onCancel }: Props) {
  const id = useId()
  return (
    <form className="space-y-4" onSubmit={event => { event.preventDefault(); onSave() }}>
      <Select id={`${id}-reason`} label="Reason" required value={reason} onChange={event => setReason(event.target.value)} className="min-h-11">
        <option value="">Choose a reason</option>
        {reasons.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </Select>
      <Textarea id={`${id}-note`} label="Note (optional)" maxLength={1000} value={note} onChange={event => setNote(event.target.value)} className="min-h-11" />
      <p>This changes the outcome only. Recorded filament and cost stay as they are.</p>
      {error && <p role="alert">{error}</p>}
      <div data-modal-footer className="flex flex-wrap gap-3">
        <Button type="submit" disabled={pending || !reason} className="min-h-11">{pending ? 'Saving…' : submitLabel}</Button>
        <Button type="button" variant="secondary" disabled={pending} onClick={onCancel} className="min-h-11">Cancel</Button>
      </div>
    </form>
  )
}

export function reasonLabel(value: string) {
  return reasons.find(([code]) => code === value)?.[1]
}
