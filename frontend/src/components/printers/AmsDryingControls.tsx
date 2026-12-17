import { requestMessage } from '../../i18n/requestError'
import { useTranslation } from '../../contexts/I18nContext'
import { useEffect, useRef, useState } from 'react'
import { onlineManager, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { getAmsCurrent, startAmsDrying, stopAmsDrying, type DryingStart } from '../../api/printers'
import { canDo } from '../../permissions'
import type { DryingControl, Printer } from '../../types/printer'
import { isRackPrinter, materialLabel } from '../../utils/shared'
import { Button } from '../ui'

const field = 'block min-h-11 min-w-0 w-full rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-input-bg)] px-3 text-base'

function UnitControl({ printerId, unit, control, active }: {
  printerId: number; unit: number; control?: DryingControl; active: boolean
}) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const [editing, setEditing] = useState<number | null>(null)
  const [waiting, setWaiting] = useState<number | null>(null)
  useEffect(() => { setEditing(null) }, [control?.hardware_id])
  useEffect(() => {
    if (waiting == null) return
    if (active) {
      setWaiting(null)
      return
    }
    const timer = window.setTimeout(() => setWaiting(null), 5 * 60 * 1000)
    return () => window.clearTimeout(timer)
  }, [waiting, active])
  const button = useRef<HTMLButtonElement>(null)
  const options = {
    networkMode: 'always' as const,
    retry: false,
    onMutate: () => {
      if (!onlineManager.isOnline() || !navigator.onLine) throw new Error(t('drying.offline'))
    },
  }
  const refresh = () => {
    setEditing(null)
    client.invalidateQueries({ queryKey: ['ams-current', printerId] })
    client.invalidateQueries({ queryKey: ['printer', String(printerId)] })
  }
  const begin = useMutation({
    ...options,
    mutationFn: (body: DryingStart) => startAmsDrying(printerId, unit, body),
    onSettled: (data, error, body) => {
      const unanswered = error?.message.includes('It may still have started.') || error?.message.startsWith('Network error.')
      if (data || unanswered) setWaiting(body.hardware_id)
      refresh()
    },
  })
  const stop = useMutation({
    ...options,
    mutationFn: (hardwareId: number | undefined) => stopAmsDrying(printerId, unit, hardwareId),
    onSettled: refresh,
  })
  // Stop supersedes an in-flight start, even if its reply arrives first.
  const latest = stop.isIdle ? begin : stop
  if (!control && latest.isIdle) return null
  const start = waiting == null && control && 'reason' in control ? control : null
  const complete = start?.hardware_id != null && start.temp_c && start.hours && start.max_hours && start.filament
  const reason = start?.reason || (start && !complete ? t('drying.wait') : null)
  const open = editing != null && editing === start?.hardware_id && !reason
  const stopId = begin.isPending ? begin.variables.hardware_id : (control?.stop ? control.hardware_id : null) ?? waiting ?? undefined
  const pending = begin.isPending || stop.isPending
  const inputId = `drying-${printerId}-${unit}`
  return (
    <section aria-label={t('drying.unit', { unit })} className="my-3 min-w-0 space-y-2 rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-card-bg)] p-3 text-sm [overflow-wrap:anywhere]">
      <div className="flex flex-wrap items-center gap-2">
        <strong>AMS {unit}</strong>
        <span className="rounded-full border border-amber-600/50 bg-amber-600/10 px-2 py-0.5 text-xs">{t('support.experimental')}</span>
        {(control?.stop || waiting != null || pending) && <Button variant="secondary" className="min-h-11 min-w-11" disabled={stop.isPending}
          onClick={() => stop.mutate(stopId)}>{t('drying.stop')}</Button>}
        {start && <button type="button" ref={button} hidden={!!open} disabled={!!reason || pending}
          aria-describedby={reason ? inputId : undefined} className="min-h-11 min-w-11 rounded-md border px-3 disabled:opacity-60"
          onClick={() => { begin.reset(); stop.reset(); setEditing(start.hardware_id) }}>{t('drying.start')}</button>}
      </div>
      {reason && <p id={inputId}>{reason}</p>}
      {open && start && <form className="space-y-2" key={`${start.filament}-${start.temp_c}-${start.hours}-${start.max_hours}`}
        onSubmit={event => {
          event.preventDefault()
          const data = new FormData(event.currentTarget)
          if (!pending) begin.mutate({ temp_c: Number(data.get('temp_c')), hours: Number(data.get('hours')), hardware_id: editing })
        }}>
        <p>{t('drying.limit', { material: materialLabel(start.filament), temp: start.temp_c })}</p>
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
          <label>{t('drying.temp')}
            <input autoFocus required type="number" name="temp_c" min={45} max={start.temp_c} step={1}
              defaultValue={start.temp_c} disabled={pending} className={field} />
          </label>
          <label>{t('drying.hours', { max: start.max_hours })}
            <input required type="number" name="hours" min={1} max={start.max_hours} step={1}
              defaultValue={start.hours} disabled={pending} className={field} />
          </label>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button type="submit" variant="primary" disabled={pending} className="min-h-11 min-w-11">{t('drying.action')}</Button>
          <Button type="button" variant="secondary" disabled={pending} className="min-h-11 min-w-11"
            onClick={() => { setEditing(null); requestAnimationFrame(() => button.current?.focus()) }}>{t('common.cancel')}</Button>
        </div>
      </form>}
      <p role="status">{latest.isPending ? t('detail.wait') : latest.data?.message}</p>
      {latest.error && <p role="alert">{requestMessage(latest.error, t)}</p>}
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
  const active = new Set<number>()
  for (const row of current.data?.units ?? []) {
    if (row.drying && row.drying.status !== 'off') active.add(row.unit)
    controls.set(row.unit, current.isError && !row.drying_control?.stop ? undefined : row.drying_control)
  }
  // A fresh fault on the printer card must immediately replace a cached start form.
  for (const reading of printer.ams_drying ?? []) {
    if (reading.status === 'off') continue
    active.add(reading.unit)
    const currentControl = controls.get(reading.unit)
    if (!currentControl?.stop) controls.set(reading.unit, reading.status === 'stopping' || current.data?.can_stop_drying !== true
      ? undefined : { stop: true, hardware_id: currentControl?.hardware_id })
  }
  return <>{Array.from(controls, ([number, control]) => (
    <UnitControl key={number} printerId={printer.id} unit={number + 1} control={control} active={active.has(number)} />
  ))}</>
}
