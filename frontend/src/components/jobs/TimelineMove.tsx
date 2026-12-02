import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { format } from 'date-fns'
import toast from 'react-hot-toast'
import { jobActions } from '../../api'
import type { Printer } from '../../types'
import { parseServerDate } from '../../utils/shared'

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
  const [open, setOpen] = useState(false)
  const move = useTimelineMove()
  const [selected, setSelected] = useState(printerId)
  const [time, setTime] = useState(() => format(parseServerDate(start), "yyyy-MM-dd'T'HH:mm"))
  const destination = printers.some(p => p.id === selected) ? selected : printers[0]?.id
  const field = 'block min-h-11 w-full min-w-0 rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-input-bg)] px-2'
  return (
    <div className="rounded-md border border-[var(--brand-card-border)] px-3">
      <button type="button" aria-expanded={open} className="min-h-11 min-w-11 font-medium" onClick={() => setOpen(!open)}>Move</button>
      {open && (destination == null ? <p className="pb-3">No printers are available for this job.</p> : (
        <form className="space-y-3 pb-3" onSubmit={event => {
          event.preventDefault()
          if (!move.isPending) move.mutate({ jobId, printerId: destination, scheduledStart: new Date(time).toISOString() }, { onSuccess: onMoved })
        }}>
          <label className="block">Printer
            <select className={field} value={destination} onChange={event => setSelected(Number(event.target.value))}>
              {printers.map(p => <option key={p.id} value={p.id}>{p.nickname || p.name}</option>)}
            </select>
          </label>
          <label className="block">Start time
            <input type="datetime-local" required className={field} value={time} onChange={event => setTime(event.target.value)} />
          </label>
          {move.isError && <p role="alert">{move.error.message}</p>}
          <button type="submit" disabled={move.isPending} className="min-h-11 rounded-md bg-[var(--brand-input-bg)] px-4">
            {move.isPending ? 'Moving…' : 'Move job'}
          </button>
        </form>
      ))}
    </div>
  )
}
