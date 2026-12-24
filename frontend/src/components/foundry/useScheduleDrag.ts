import { useEffect, useId, useRef, useState, type MouseEvent, type PointerEvent as ReactPointerEvent, type RefObject } from 'react'
import toast from 'react-hot-toast'
import { useTranslation } from '../../contexts/I18nContext'
import { useMediaQuery } from '../../hooks/useMediaQuery'
import { canDo } from '../../permissions'
import { SLOT_MINUTES, timelineSlot, useTimelineMove } from '../jobs/TimelineMove'

type Drag = { pointerId: number; jobId: number; x: number; y: number; duration: number; bar: HTMLButtonElement; moved: boolean }
type Preview = { printerId: number; left: number; width: number; time: Date }

export function useSupportsScheduleDrag() {
  return useMediaQuery('(min-width: 768px) and (any-pointer: fine)')
}

export function useScheduleDrag(chart: RefObject<HTMLDivElement>, timeline: boolean, start: number, hours: number) {
  const { t } = useTranslation()
  const supportsDrag = useSupportsScheduleDrag()
  const enabled = timeline && supportsDrag && canDo('timeline.move')
  const helpId = useId()
  const { mutate } = useTimelineMove(error => toast.error(t('planner.move_failed', { message: error.message })))
  const [preview, setPreview] = useState<Preview | null>(null)
  const drag = useRef<Drag | null>(null)
  const suppressClick = useRef(false)

  useEffect(() => {
    if (!enabled) return
    function cancel() {
      if (!drag.current) return
      drag.current = null
      setPreview(null)
    }
    function escape(event: KeyboardEvent) {
      if (event.key === 'Escape') cancel()
    }
    function lost(event: PointerEvent) {
      if (event.pointerId === drag.current?.pointerId) cancel()
    }
    function update(event: PointerEvent) {
      const active = drag.current
      if (!active || active.pointerId !== event.pointerId) return
      const { clientX: x, clientY: y } = event
      const released = event.type === 'pointerup'
      if (!released && event.buttons === 0) return cancel()
      if (Math.hypot(x - active.x, y - active.y) < 5) {
        // Only a gesture that stayed inside the threshold can open the job or chooser.
        if (released) {
          suppressClick.current = active.moved
          cancel()
        } else setPreview(null)
        return
      }
      active.moved = true
      // Pointer capture keeps events on the source. Hit-test the visible lane again at release.
      const hit = document.elementFromPoint(x, y)
      const lane = hit?.closest<HTMLElement>('.f-lane-timed')
      if (!lane || !chart.current?.contains(lane) || hit.closest('.reservation-lane')) {
        if (released) cancel()
        else setPreview(null)
        return
      }
      const rect = lane.getBoundingClientRect()
      const slots = hours * 60 / SLOT_MINUTES
      const { index, time } = timelineSlot(start, x - rect.left, rect.width / slots)
      const printerId = Number(lane.dataset.printerId)
      if (released) {
        cancel()
        if (active.bar.isConnected && active.bar.dataset.movable && canDo('timeline.move')) {
          mutate({ jobId: active.jobId, printerId, scheduledStart: time.toISOString() })
        }
      } else {
        const left = index / slots * 100
        // Keep the rest of the fleet still while the pointer stays in this slot.
        setPreview(previous => previous?.printerId === printerId && previous.left === left ? previous : {
          printerId, left, width: Math.min(100 - left, active.duration / (hours * 3600000) * 100), time,
        })
      }
    }
    // A new press with the same pointer also proves we missed a release.
    window.addEventListener('pointerdown', lost, true)
    window.addEventListener('pointermove', update)
    window.addEventListener('pointerup', update)
    window.addEventListener('pointercancel', lost)
    window.addEventListener('lostpointercapture', lost)
    window.addEventListener('keydown', escape)
    window.addEventListener('blur', cancel)
    return () => {
      cancel()
      window.removeEventListener('pointerdown', lost, true)
      window.removeEventListener('pointermove', update)
      window.removeEventListener('pointerup', update)
      window.removeEventListener('pointercancel', lost)
      window.removeEventListener('lostpointercapture', lost)
      window.removeEventListener('keydown', escape)
      window.removeEventListener('blur', cancel)
    }
  }, [chart, enabled, start, hours, mutate])

  function begin(event: ReactPointerEvent<HTMLButtonElement>, jobId: number, duration: number) {
    if (drag.current || !event.isPrimary || event.button !== 0 || !['mouse', 'pen'].includes(event.pointerType)) return
    if (event.ctrlKey || event.altKey || event.metaKey || event.shiftKey) return
    event.currentTarget.setPointerCapture?.(event.pointerId)
    suppressClick.current = true
    drag.current = { pointerId: event.pointerId, jobId, duration, bar: event.currentTarget, x: event.clientX, y: event.clientY, moved: false }
  }

  // Browsers dispatch a click on the capturing button even after a drop or Escape.
  const handlers = {
    onPointerDownCapture: () => { if (!drag.current) suppressClick.current = false },
    onClickCapture: (event: MouseEvent) => {
      if (event.detail && suppressClick.current) event.stopPropagation()
    },
  }
  return { enabled, helpId, preview, begin, handlers }
}
