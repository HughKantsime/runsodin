import { useEffect, useRef, useState } from 'react'
import type { TimelineSlot } from '../../types'

/** A move can replace the drawer opener with a new button in another printer row. */
export function useTimelineDetail() {
  const [selected, setSelected] = useState<Partial<TimelineSlot> | null>(null)
  const region = useRef<HTMLElement | null>(null)
  const movedJob = useRef<number | null>(null)

  useEffect(() => {
    if (!selected && movedJob.current != null) {
      region.current?.querySelector<HTMLButtonElement>(`button[data-timeline-job="${movedJob.current}"]`)?.focus()
      movedJob.current = null
    }
  }, [selected])

  return {
    selected,
    open(block: Partial<TimelineSlot>, origin: HTMLElement | null) {
      region.current = origin
      setSelected(block)
    },
    close: () => setSelected(null),
    onMoved() {
      movedJob.current = selected?.job_id ?? null
      setSelected(null)
    },
  }
}
