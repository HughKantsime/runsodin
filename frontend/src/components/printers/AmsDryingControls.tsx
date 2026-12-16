import { useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { getAmsCurrent, startAmsDrying, stopAmsDrying, type DryingStart } from '../../api/printers'
import { canDo } from '../../permissions'
import type { DryingControl, Printer } from '../../types/printer'
import { isRackPrinter, materialLabel } from '../../utils/shared'
import { Button } from '../ui'

const field = 'block min-h-11 min-w-0 w-full rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-input-bg)] px-3 text-base'

function UnitControl({ printerId, unit, control }: { printerId: number; unit: number; control?: DryingControl }) {
  const client = useQueryClient()
  const [editing, setEditing] = useState(false)
  const button = useRef<HTMLButtonElement>(null)
  const send = useMutation({
    mutationFn: (body: DryingStart | null) => body ? startAmsDrying(printerId, unit, body) : stopAmsDrying(printerId, unit),
    retry: false,
    onSettled: () => {
      setEditing(false)
      client.invalidateQueries({ queryKey: ['ams-current', printerId] })
      client.invalidateQueries({ queryKey: ['printer', String(printerId)] })
    },
  })
  if (!control && send.isIdle) return null
  const start = control && 'reason' in control ? control : null
  const complete = start?.temp_c && start.hours && start.max_hours && start.filament
  const reason = start?.reason || (start && !complete ? 'Wait for the printer to report the filament.' : null)
  const open = editing && start && !reason
  const pending = send.isPending
  const inputId = `drying-${printerId}-${unit}`
  return (
    <section aria-label={`AMS ${unit} drying`} className="my-3 min-w-0 space-y-2 rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-card-bg)] p-3 text-sm [overflow-wrap:anywhere]">
      <div className="flex flex-wrap items-center gap-2">
        <strong>AMS {unit}</strong>
        <span className="rounded-full border border-amber-600/50 bg-amber-600/10 px-2 py-0.5 text-xs">Experimental</span>
        {control?.stop && <Button variant="secondary" className="min-h-11 min-w-11" disabled={pending}
          onClick={() => send.mutate(null)}>Stop drying</Button>}
        {start && <button type="button" ref={button} hidden={!!open} disabled={!!reason || pending}
          aria-describedby={reason ? inputId : undefined} className="min-h-11 min-w-11 rounded-md border px-3 disabled:opacity-60"
          onClick={() => { send.reset(); setEditing(true) }}>Dry filament</button>}
      </div>
      {reason && <p id={inputId}>{reason}</p>}
      {open && start && <form className="space-y-2" key={`${start.filament}-${start.temp_c}-${start.hours}-${start.max_hours}`}
        onSubmit={event => {
          event.preventDefault()
          const data = new FormData(event.currentTarget)
          if (!pending) send.mutate({ temp_c: Number(data.get('temp_c')), hours: Number(data.get('hours')) })
        }}>
        <p>{materialLabel(start.filament)} sets the limit of {start.temp_c} °C.</p>
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
          <label>Temperature (°C)
            <input autoFocus required type="number" name="temp_c" min={45} max={start.temp_c} step={1}
              defaultValue={start.temp_c} disabled={pending} className={field} />
          </label>
          <label>Hours (1 to {start.max_hours})
            <input required type="number" name="hours" min={1} max={start.max_hours} step={1}
              defaultValue={start.hours} disabled={pending} className={field} />
          </label>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button type="submit" variant="primary" disabled={pending} className="min-h-11 min-w-11">Dry</Button>
          <Button type="button" variant="secondary" disabled={pending} className="min-h-11 min-w-11"
            onClick={() => { setEditing(false); requestAnimationFrame(() => button.current?.focus()) }}>Cancel</Button>
        </div>
      </form>}
      <p role="status">{pending ? 'Waiting for the printer…' : send.data?.message}</p>
      {send.error && <p role="alert">{send.error.message}</p>}
    </section>
  )
}

export default function AmsDryingControls({ printer }: { printer: Printer }) {
  const allowed = printer.api_type === 'bambu' && !printer.unidentified_rack && !isRackPrinter(printer) && canDo('printers.edit')
  const current = useQuery({
    queryKey: ['ams-current', printer.id],
    queryFn: () => getAmsCurrent(printer.id),
    enabled: allowed,
    refetchInterval: 10000,
  })
  if (!allowed) return null
  const controls = new Map<number, DryingControl | undefined>()
  for (const row of current.data?.units ?? []) {
    controls.set(row.unit, current.isError && !row.drying_control?.stop ? undefined : row.drying_control)
  }
  // A fresh fault on the printer card must immediately replace a cached start form.
  for (const reading of printer.ams_drying ?? []) {
    if (reading.status !== 'off') controls.set(reading.unit, reading.status === 'stopping' ? undefined : { stop: true })
  }
  return <>{Array.from(controls, ([number, control]) => (
    <UnitControl key={number} printerId={printer.id} unit={number + 1} control={control} />
  ))}</>
}
