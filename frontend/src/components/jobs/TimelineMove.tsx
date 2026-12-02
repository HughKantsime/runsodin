import { useId, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import { config, jobActions } from '../../api'
import type { Printer } from '../../types'
import { parseServerDate } from '../../utils/shared'
import { farmInstants, farmWallMinute, zoneShortName } from '../../utils/farmTime'

type Move = { jobId: number; printerId: number; scheduledStart: string }

export function movableStatus(status: string) {
  return status === 'scheduled' || status === 'pending'
}

export function useTimelineMove(onError?: (error: Error) => void) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ jobId, printerId, scheduledStart }: Move) => jobActions.move(jobId, printerId, scheduledStart),
    onError,
    onSuccess: async (_, { jobId, scheduledStart }) => {
      const refreshed = client.invalidateQueries({ queryKey: ['timeline'] })
      client.invalidateQueries({ queryKey: ['jobs'] })
      client.invalidateQueries({ queryKey: ['job', jobId] })
      const farm = await client.ensureQueryData({ queryKey: ['config'], queryFn: () => config.get() }).catch(() => undefined)
      const zone = farm?.farm_timezone_effective?.zone
      const start = new Date(scheduledStart)
      toast.success(zone ? `Moved job to ${farmWallMinute(start, zone).replace('T', ' ')} (${zoneShortName(zone, start)})` : 'Moved job')
      await refreshed
    },
  })
}

type Props = {
  jobId: number
  printerId: number
  start: string
  printers: Printer[]
  onMoved: () => void
}

export function TimelineMove({ jobId, printerId, start, printers, onMoved }: Props) {
  const zoneNote = useId()
  const [open, setOpen] = useState(false)
  const move = useTimelineMove()
  const [selected, setSelected] = useState(printerId)
  const [editedTime, setEditedTime] = useState<string | null>(null)
  const [occurrence, setOccurrence] = useState('')
  const [timeError, setTimeError] = useState('')
  const farm = useQuery({ queryKey: ['config'], queryFn: () => config.get(), enabled: open, staleTime: 30000 })
  const zone = farm.data?.farm_timezone_effective?.zone
  const original = parseServerDate(start)
  const time = editedTime ?? (zone ? farmWallMinute(original, zone) : '')
  const instants = open && zone ? farmInstants(time, zone) : []
  const originalMinute = Math.floor(original.getTime() / 60000) * 60000
  const originalOccurrence = editedTime === null ? instants.find(iso => Date.parse(iso) === originalMinute) : ''
  const chosen = instants.length === 1 ? instants[0] : occurrence || originalOccurrence || ''
  const clearError = () => {
    setTimeError('')
    if (move.isError) move.reset()
  }
  const destination = printers.some(p => p.id === selected) ? selected : printers[0]?.id
  const touchTarget = 'max-sm:min-h-[44px] max-sm:min-w-[44px]'
  const field = `${touchTarget} block w-full min-w-0 rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-input-bg)] px-2 py-1.5 text-sm`
  return (
    <div className="rounded-md border border-[var(--brand-card-border)] px-3">
      <button type="button" aria-expanded={open} className={`${touchTarget} py-1.5 text-sm font-medium`} onClick={() => setOpen(!open)}>Move</button>
      {open && (destination == null ? <p className="pb-3">No printers are available for this job.</p> : (
        <form className="space-y-3 pb-3" onSubmit={event => {
          event.preventDefault()
          if (move.isPending || !zone) return
          if (instants.length === 0) {
            setTimeError(`That clock time does not exist in ${zone}.`)
            return
          }
          if (!instants.includes(chosen)) {
            setTimeError(`That clock time occurs twice in ${zone}. Choose an occurrence.`)
            return
          }
          // Preserve the original seconds and milliseconds when only the printer changes.
          const scheduledStart = editedTime === null && !occurrence ? original.toISOString() : chosen
          setTimeError('')
          move.mutate({ jobId, printerId: destination, scheduledStart }, { onSuccess: onMoved })
        }}>
          <label className="block">Printer
            <select className={field} value={destination} disabled={move.isPending} onChange={event => {
              setSelected(Number(event.target.value))
              clearError()
            }}>
              {printers.map(p => <option key={p.id} value={p.id}>{p.nickname || p.name}</option>)}
            </select>
          </label>
          <label className="block">Start time
            <input type="datetime-local" required aria-describedby={zone ? zoneNote : undefined} disabled={!zone || move.isPending} className={field} value={time} onChange={event => {
              setEditedTime(event.target.value)
              setOccurrence('')
              clearError()
            }} />
          </label>
          {instants.length > 1 && <label className="block">Occurrence
            <select className={field} value={chosen} disabled={move.isPending} onChange={event => {
              setOccurrence(event.target.value)
              clearError()
            }}>
              <option value="" disabled>Choose an occurrence</option>
              {instants.map((iso, i) => <option key={iso} value={iso}>
                {i === 0 ? 'Earlier' : 'Later'} ({zoneShortName(zone, new Date(iso))})
              </option>)}
            </select>
          </label>}
          {zone ? <p id={zoneNote} className="text-sm">Farm time ({zone})</p> : farm.isFetching ? <p>Loading farm time zone…</p> :
            <p role="alert">Could not load the farm time zone. <button type="button" className={touchTarget} onClick={() => farm.refetch()}>Retry</button></p>}
          {timeError && <p role="alert">{timeError}</p>}
          {move.isError && <p role="alert">{move.error.message}</p>}
          <button type="submit" disabled={move.isPending || !zone} className={`${touchTarget} rounded-md bg-[var(--brand-input-bg)] px-4 py-1.5 text-sm`}>
            {move.isPending ? 'Moving…' : 'Move job'}
          </button>
        </form>
      ))}
    </div>
  )
}
