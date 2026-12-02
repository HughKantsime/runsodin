import { useId, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { format } from 'date-fns'
import toast from 'react-hot-toast'
import { config, jobActions } from '../../api'
import type { Printer } from '../../types'
import { parseServerDate } from '../../utils/shared'
import { farmInstant, farmWallMinute } from '../../utils/farmTime'

type Move = { jobId: number; printerId: number; scheduledStart: string }

export function movableStatus(status: string) {
  return status === 'scheduled' || status === 'pending'
}

export function useTimelineMove() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ jobId, printerId, scheduledStart }: Move) => jobActions.move(jobId, printerId, scheduledStart),
    onSuccess: (_, { jobId, scheduledStart }) => {
      client.invalidateQueries({ queryKey: ['timeline'] })
      client.invalidateQueries({ queryKey: ['jobs'] })
      client.invalidateQueries({ queryKey: ['job', jobId] })
      toast.success(`Moved job to ${format(new Date(scheduledStart), 'MMM d HH:mm')}`)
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
  const [timeError, setTimeError] = useState('')
  const farm = useQuery({ queryKey: ['config'], queryFn: () => config.get(), enabled: open, staleTime: 30000 })
  const zone = farm.data?.farm_timezone_effective?.zone
  const time = editedTime ?? (zone ? farmWallMinute(parseServerDate(start), zone) : '')
  const destination = printers.some(p => p.id === selected) ? selected : printers[0]?.id
  const touchTarget = 'min-h-11 max-sm:min-h-[44px] max-sm:min-w-[44px]'
  const field = `${touchTarget} block w-full min-w-0 rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-input-bg)] px-2`
  return (
    <div className="rounded-md border border-[var(--brand-card-border)] px-3">
      <button type="button" aria-expanded={open} className={`${touchTarget} min-w-11 font-medium`} onClick={() => setOpen(!open)}>Move</button>
      {open && (destination == null ? <p className="pb-3">No printers are available for this job.</p> : (
        <form className="space-y-3 pb-3" onSubmit={event => {
          event.preventDefault()
          if (move.isPending || !zone) return
          try {
            const scheduledStart = editedTime === null ? parseServerDate(start).toISOString() : farmInstant(time, zone, true)
            setTimeError('')
            move.mutate({ jobId, printerId: destination, scheduledStart }, { onSuccess: onMoved })
          } catch (error) {
            setTimeError((error as Error).message)
          }
        }}>
          <label className="block">Printer
            <select className={field} value={destination} onChange={event => setSelected(Number(event.target.value))}>
              {printers.map(p => <option key={p.id} value={p.id}>{p.nickname || p.name}</option>)}
            </select>
          </label>
          <label className="block">Start time
            <input type="datetime-local" required aria-describedby={zone ? zoneNote : undefined} disabled={!zone} className={field} value={time} onChange={event => {
              setEditedTime(event.target.value)
              setTimeError('')
            }} />
          </label>
          {zone ? <p id={zoneNote} className="text-sm">Farm time ({zone})</p> : farm.isFetching ? <p>Loading farm time zone…</p> :
            <p role="alert">Could not load the farm time zone. <button type="button" className="min-h-11" onClick={() => farm.refetch()}>Retry</button></p>}
          {timeError && <p role="alert">{timeError}</p>}
          {move.isError && <p role="alert">{move.error.message}</p>}
          <button type="submit" disabled={move.isPending || !zone} className={`${touchTarget} rounded-md bg-[var(--brand-input-bg)] px-4`}>
            {move.isPending ? 'Moving…' : 'Move job'}
          </button>
        </form>
      ))}
    </div>
  )
}
