import WaitingJobs from '../../components/jobs/WaitingJobs'
import { jobStatusLabel } from '../../components/jobs/jobUtils'
import { useTranslation } from '../../contexts/I18nContext'
import { durationLabel } from '../../utils/shared'
import { farmDayBreaks } from '../../utils/farmTime'
import ReservationLane from '../../components/jobs/ReservationLane'
import PageState from '../../components/ui/PageState'
import { useFoundry } from '../../hooks/themePreferences'
import { FoundryTimeline } from '../../components/foundry/ScheduleLane'
import { useSupportsScheduleDrag } from '../../components/foundry/useScheduleDrag'
import { displayName } from '../../utils/displayName'
import { movableStatus, SLOT_MINUTES, timelineSlot, useTimelineMove } from '../../components/jobs/TimelineMove'
import { useTimelineDetail } from '../../components/jobs/useTimelineDetail'
import BlockDetail from '../../components/jobs/TimelineJobDetail'
import AddVisitControl from '../../components/jobs/AddVisitControl'
import { timelineBands } from '../../utils/attendedHours'
import { useState, useRef, useEffect, useCallback } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  ChevronLeft,
  ChevronRight,
  ZoomIn,
  ZoomOut,
  Calendar as CalendarIcon,
  GripVertical,
  Clock,
  CalendarX2,
} from 'lucide-react'
import { format, addDays, startOfDay, differenceInMinutes, isSameDay } from 'date-fns'
import { useNavigate } from 'react-router-dom'
import clsx from 'clsx'
import toast from 'react-hot-toast'

import { timeline, printers } from '../../api'
import type { TimelineSlot } from '../../types'
import DetailDrawer from '../../components/shared/DetailDrawer'
import { canDo } from '../../permissions'
import { StatusBadge } from '../../components/ui'

function parseUTC(dateStr) {
  if (!dateStr) return null
  if (!dateStr.endsWith('Z') && !dateStr.includes('+')) {
    dateStr = dateStr + 'Z'
  }
  return new Date(dateStr)
}

const ROW_HEIGHT = 56
const PRINTER_COL_WIDTH = 120
const ZOOM_MIN = 10
const ZOOM_MAX = 60

const statusColors = {
  pending: 'bg-status-pending',
  scheduled: 'bg-status-scheduled',
  printing: 'bg-status-printing',
  completed: 'bg-status-completed',
  failed: 'bg-status-failed',
}

function TimelineHeader({ startDate, days, slotWidth, zone }) {
  const { t } = useTranslation()
  const clock = new Intl.DateTimeFormat('en-GB', { timeZone: zone, hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })
  const slots = []
  const totalSlots = days * (24 * 60 / SLOT_MINUTES)

  for (let i = 0; i < totalSlots; i++) {
    const slotTime = new Date(startDate.getTime() + i * SLOT_MINUTES * 60 * 1000)
    const time = clock.format(slotTime)
    const isHourMark = time.endsWith(':00')
    const isDayStart = time === '00:00'
    
    slots.push(
      <div
        key={i}
        className={clsx(
          'shrink-0 border-r border-[var(--chart-grid)] text-center text-xs',
          isDayStart && 'border-l-2 border-l-[var(--brand-text-muted)]'
        )}
        style={{ width: slotWidth }}
      >
        {isHourMark && (
          <span className="text-[var(--brand-text-muted)]">
            {time}
          </span>
        )}
      </div>
    )
  }

  return (
    <div className="flex bg-[var(--brand-card-bg)] border-b border-[var(--brand-card-border)] sticky top-0 z-50">
      <div
        className="shrink-0 sticky left-0 z-[60] bg-[var(--brand-card-bg)] border-r border-[var(--brand-card-border)] px-3 py-2 font-medium text-sm"
        style={{ width: PRINTER_COL_WIDTH }}
      >
        {t('common.printer')}{zone && <div className="truncate text-xs font-normal" title={zone}>{zone}</div>}
      </div>
      <div className="flex overflow-hidden">
        {slots}
      </div>
    </div>
  )
}

function TimelineDateHeader({ startDate, days, slotWidth, zone }) {
  const dayHeaders = []
  const end = +startDate + days * 86400000
  const boundaries = zone ? [+startDate, ...farmDayBreaks(+startDate, end, zone), end] : null
  const dayName = zone && new Intl.DateTimeFormat(undefined, { timeZone: zone, weekday: 'short' })
  const dayLabel = zone && new Intl.DateTimeFormat(undefined, { timeZone: zone, month: 'short', day: 'numeric' })
  const count = boundaries ? boundaries.length - 1 : days

  for (let d = 0; d < count; d++) {
    const day = boundaries ? new Date(boundaries[d]) : addDays(startDate, d)
    const isToday = boundaries ? Date.now() >= boundaries[d] && Date.now() < boundaries[d + 1] : isSameDay(day, new Date())
    const slots = boundaries ? (boundaries[d + 1] - boundaries[d]) / (SLOT_MINUTES * 60000) : 24 * 60 / SLOT_MINUTES

    dayHeaders.push(
      <div
        key={d}
        className={clsx(
          'shrink-0 text-center py-1 border-r border-[var(--brand-card-border)] text-sm',
          isToday ? 'bg-[var(--brand-primary)]/10 text-[var(--brand-primary)]' : 'text-[var(--brand-text-secondary)]'
        )}
        style={{ width: slotWidth * slots }}
      >
        <span className="font-medium">{dayName ? dayName.format(day) : format(day, 'EEE')}</span>
        <span className="ml-2 text-[var(--brand-text-muted)]">{dayLabel ? dayLabel.format(day) : format(day, 'MMM d')}</span>
      </div>
    )
  }

  return (
    <div className="flex bg-[var(--brand-content-bg)] border-b border-[var(--brand-card-border)]">
      <div
        className="shrink-0 sticky left-0 z-20 bg-[var(--brand-content-bg)] border-r border-[var(--brand-card-border)]"
        style={{ width: PRINTER_COL_WIDTH }}
      />
      <div className="flex">
        {dayHeaders}
      </div>
    </div>
  )
}

function NowIndicator({ startDate, slotWidth }) {
  const now = new Date()
  const minutesFromStart = differenceInMinutes(now, startDate)
  
  if (minutesFromStart < 0) return null
  
  const left = PRINTER_COL_WIDTH + (minutesFromStart / SLOT_MINUTES) * slotWidth

  return (
    <div
      data-testid="timeline-now-line"
      className="absolute top-0 bottom-0 w-0.5 bg-red-500 z-20 pointer-events-none"
      style={{ left }}
    >
      <div className="absolute -top-1 -left-1 w-2 h-2 bg-red-500 rounded-full" />
    </div>
  )
}

function slotKey(slot: TimelineSlot) {
  if (slot.job_id != null) return `job-${slot.job_id}`
  if (slot.mqtt_job_id != null) return `print-${slot.mqtt_job_id}`
  return `${slot.printer_id}-${slot.start}`
}

function MobileTimelineList({ slots, printersData, onSelectBlock, attendedEnabled }) {
  const { t } = useTranslation()
  // Build a printer lookup map
  const printerMap = {}
  printersData?.forEach((p) => {
    printerMap[p.id] = p.nickname || p.name
  })

  // Flatten all slots, compute durations, sort by start time descending (most recent first)
  const items = (slots || [])
    .filter((s) => !s.is_setup)
    .map((slot) => {
      const start = parseUTC(slot.start)
      const end = parseUTC(slot.end)
      const durationMin = start && end ? differenceInMinutes(end, start) : 0
      return {
        ...slot,
        _start: start,
        _durationLabel: durationLabel(durationMin, t),
        _printerName: slot.printer_name || printerMap[slot.printer_id] || t('planner.printer_number', { printer_id: slot.printer_id }),
      }
    })
    .sort((a, b) => (b._start?.getTime() || 0) - (a._start?.getTime() || 0))

  if (items.length === 0) {
    return (
      <div className="flex flex-col items-center justify-center py-16 text-[var(--brand-text-muted)] gap-3">
        <CalendarX2 size={32} className="text-[var(--brand-text-muted)]" />
        <p className="text-sm">{t('dashboard.none')}</p>
      </div>
    )
  }

  // Group items by date for section headers
  let lastDateLabel = null

  return (
    <div className="space-y-2 p-3">
      {items.map((item) => {
        const dateLabel = item._start ? format(item._start, 'EEE, MMM d') : t('common.unknown')
        const showHeader = dateLabel !== lastDateLabel
        lastDateLabel = dateLabel

        return (
          <div key={slotKey(item)}>
            {showHeader && (
              <h3 className="text-xs font-medium text-[var(--brand-text-muted)] uppercase tracking-wide pt-2 pb-1 first:pt-0">
                {dateLabel}
              </h3>
            )}
            <button type="button" data-timeline-job={item.job_id} onClick={() => onSelectBlock(item)}
              className="min-h-11 w-full rounded-md border border-transparent bg-[var(--brand-card-bg)] p-3 text-left shadow-[var(--brand-card-shadow)] transition-colors hover:brightness-110 active:border-[var(--brand-text-muted)]">
              <span className="flex items-start justify-between gap-3">
                <span className="flex-1 min-w-0">
                  <span className="block text-sm font-medium text-[var(--brand-text-primary)] truncate">
                    {displayName(item, t('common.unnamed_print'))}
                  </span>
                  <span className="block text-xs text-[var(--brand-text-secondary)] mt-0.5 truncate">
                    {item._printerName}
                  </span>
                  <span className="flex items-center gap-3 mt-1.5 text-xs text-[var(--brand-text-muted)]">
                    <span className="flex items-center gap-1">
                      <Clock size={12} />
                      {item._start ? format(item._start, 'HH:mm') : '--'}
                    </span>
                    <span>{item._durationLabel}</span>
                  </span>
                </span>
                <span className={clsx('shrink-0 pt-0.5', (attendedEnabled || item.deadline_state) && 'flex items-center gap-1.5')}>
                  {item.deadline_state === 'late' && (
                    <span data-deadline-state="late" className="px-1.5 py-0.5 rounded text-xs font-medium bg-red-900/60 text-red-300">{t('jobs.late')}</span>
                  )}
                  {item.deadline_state === 'tight' && (
                    <span data-deadline-state="tight" className="px-1.5 py-0.5 rounded text-xs font-medium bg-amber-900/50 text-amber-300">{t('jobs.tight')}</span>
                  )}
                  <StatusBadge localized label={t.locale === 'en' ? undefined : jobStatusLabel(item.status, t)} status={item.status} size="sm" kind="job" />
                </span>
              </span>
            </button>
          </div>
        )
      })}
    </div>
  )
}

export default function Timeline() {
  const { t } = useTranslation()
  const supportsDrag = useSupportsScheduleDrag()
  return useFoundry() ? <><FoundryTimeline /><details className="f-planning">
    <summary>{canDo('timeline.move') && <span>{supportsDrag ? t('planner.drag_in_chart') : t('planner.move_in_details')} </span>}{t('planner.open_the_job_planner')}</summary>
    <ClassicTimeline />
  </details></> : <ClassicTimeline />
}

function ClassicTimeline() {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const containerRef = useRef(null)
  const scrollAreaRef = useRef(null)
  const [startDate, setStartDate] = useState(() => startOfDay(new Date()))
  const [days, setDays] = useState(7)
  const [slotWidth, setSlotWidth] = useState(20)

  const dragRef = useRef<{ active: boolean; job: { start: string; end: string; job_id: number } | null; printerId: number | null; slotIndex: number | null; newStartTime: Date | null; startX?: number; startY?: number }>({
    active: false,
    job: null,
    printerId: null,
    slotIndex: null,
    newStartTime: null
  })

  const [dragUI, setDragUI] = useState({ active: false, printerId: null, left: 0, width: 0, label: '', jobId: null })
  const mobileListRef = useRef<HTMLDivElement>(null)
  const detail = useTimelineDetail()
  const selectedBlock = detail.selected

  const { data: printersData } = useQuery({
    queryKey: ['printers', 'active'],
    queryFn: () => printers.list(true),
  })

  const { data: timelineData, isLoading } = useQuery({
    queryKey: ['timeline', startDate.toISOString(), days],
    queryFn: () => timeline.get(startDate.toISOString(), days),
    refetchInterval: 30000,
  })

  // A background update can change every slot without changing the visible range.
  const hasTimeline = !!timelineData
  const scrollToNow = useCallback(() => {
    if (!scrollAreaRef.current || !hasTimeline) return
    const now = new Date()
    const minutesFromStart = differenceInMinutes(now, startDate)
    if (minutesFromStart < 0) return
    const nowLeft = (minutesFromStart / SLOT_MINUTES) * slotWidth
    const containerWidth = scrollAreaRef.current.clientWidth
    scrollAreaRef.current.scrollLeft = Math.max(0, nowLeft - containerWidth / 2)
  }, [hasTimeline, startDate, slotWidth])

  useEffect(scrollToNow, [scrollToNow, days])

  const calendarZone = timelineData?.reservations_enabled ? timelineData.farm_timezone : undefined
  const canMove = canDo('timeline.move')

  const moveJobMutation = useTimelineMove(error => toast.error(t('planner.move_failed', { message: error.message })))

  const handleDragMove = useCallback((clientX, clientY) => {
    if (!dragRef.current.active || !containerRef.current) return

    const gridElements = containerRef.current.querySelectorAll('.timeline-grid')
    let targetPrinterId = null
    let targetRect = null

    gridElements.forEach((el) => {
      const rect = el.getBoundingClientRect()
      if (clientY >= rect.top && clientY <= rect.bottom) {
        targetPrinterId = parseInt(el.dataset.printerId)
        targetRect = rect
      }
    })

    if (targetPrinterId && targetRect) {
      const x = clientX - targetRect.left
      const { index: idx, time: newTime } = timelineSlot(startDate.getTime(), x, slotWidth)

      const job = dragRef.current.job
      const durationMinutes = differenceInMinutes(parseUTC(job.end), parseUTC(job.start))
      const durationSlots = Math.ceil(durationMinutes / SLOT_MINUTES)

      dragRef.current.printerId = targetPrinterId
      dragRef.current.slotIndex = idx
      dragRef.current.newStartTime = newTime

      setDragUI({
        active: true,
        printerId: targetPrinterId,
        left: idx * slotWidth,
        width: durationSlots * slotWidth - 2,
        label: format(newTime, 'MMM d HH:mm'),
        jobId: job.job_id
      })
    }
  }, [slotWidth, startDate])

  const handleDragEnd = useCallback((clientX, clientY) => {
    if (!dragRef.current.active) return

    const { job, printerId, newStartTime, startX, startY } = dragRef.current
    const dx = clientX - (startX || 0)
    const dy = clientY - (startY || 0)
    const distance = Math.sqrt(dx * dx + dy * dy)

    if (distance < 5 && job) {
      detail.open(job, scrollAreaRef.current)
    } else if (job && printerId && newStartTime) {
      const isoTime = newStartTime.toISOString()
      moveJobMutation.mutate({
        jobId: job.job_id,
        printerId: printerId,
        scheduledStart: isoTime
      })
    }

    dragRef.current = { active: false, job: null, printerId: null, slotIndex: null, newStartTime: null }
    setDragUI({ active: false, printerId: null, left: 0, width: 0, label: '', jobId: null })
  }, [moveJobMutation, detail])

  useEffect(() => {
    const handleMouseMove = (e) => handleDragMove(e.clientX, e.clientY)
    const handleMouseUp = (e) => handleDragEnd(e.clientX, e.clientY)
    const handleTouchMove = (e) => {
      if (!dragRef.current.active) return
      e.preventDefault()
      const touch = e.touches[0]
      handleDragMove(touch.clientX, touch.clientY)
    }
    const handleTouchEnd = (e) => {
      if (!dragRef.current.active) return
      const touch = e.changedTouches[0]
      handleDragEnd(touch.clientX, touch.clientY)
    }

    window.addEventListener('mousemove', handleMouseMove)
    window.addEventListener('mouseup', handleMouseUp)
    window.addEventListener('touchmove', handleTouchMove, { passive: false })
    window.addEventListener('touchend', handleTouchEnd)

    return () => {
      window.removeEventListener('mousemove', handleMouseMove)
      window.removeEventListener('mouseup', handleMouseUp)
      window.removeEventListener('touchmove', handleTouchMove)
      window.removeEventListener('touchend', handleTouchEnd)
    }
  }, [handleDragMove, handleDragEnd])

  const startDrag = (clientX, clientY, block) => {
    dragRef.current = {
      active: true,
      job: block,
      printerId: null,
      slotIndex: null,
      newStartTime: null,
      startX: clientX,
      startY: clientY
    }
    setDragUI(prev => ({ ...prev, active: true, jobId: block.job_id }))
  }

  const handleJobMouseDown = (e, block) => {
    e.preventDefault()
    startDrag(e.clientX, e.clientY, block)
  }

  const handleJobTouchStart = (e, block) => {
    const touch = e.touches[0]
    startDrag(touch.clientX, touch.clientY, block)
  }

  const goToPrevWeek = () => setStartDate(d => addDays(d, -7))
  const goToNextWeek = () => setStartDate(d => addDays(d, 7))
  const goToToday = () => {
    const today = startOfDay(new Date())
    if (isSameDay(today, startDate)) scrollToNow()
    else setStartDate(today)
  }

  const slotsByPrinter = {}
  timelineData?.slots?.forEach((slot) => {
    if (!slotsByPrinter[slot.printer_id]) {
      slotsByPrinter[slot.printer_id] = []
    }
    slotsByPrinter[slot.printer_id].push(slot)
  })

  const totalSlots = days * (24 * 60 / SLOT_MINUTES)
  const rangeStartMs = startDate.getTime()
  const rangeEndMs = rangeStartMs + days * 24 * 60 * 60 * 1000
  const attendedEnabled = timelineData?.attended_hours_enabled === true
  const bandsFor = timelineBands(timelineData, rangeStartMs, rangeEndMs, totalSlots * slotWidth)

  return (
    <div 
      className={clsx("h-full flex flex-col", dragUI.active && "cursor-grabbing select-none")}
      ref={containerRef}
    >
      {/* Toolbar */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 p-3 md:p-4 border-b border-[var(--brand-card-border)] bg-[var(--brand-content-bg)]">
        <div className="flex items-center gap-2">
          <button aria-label={t('planner.previous_week')} onClick={goToPrevWeek} className="p-1.5 md:p-2 bg-[var(--brand-input-bg)] hover:bg-[var(--brand-card-border)] rounded-md">
            <ChevronLeft size={18} />
          </button>
          <button onClick={goToToday} className="px-3 py-1.5 md:px-4 md:py-2 bg-[var(--brand-input-bg)] hover:bg-[var(--brand-card-border)] rounded-md flex items-center gap-2 text-sm">
            <CalendarIcon size={14} />
            {t('planner.today')}
          </button>
          <button aria-label={t('planner.next_week')} onClick={goToNextWeek} className="p-1.5 md:p-2 bg-[var(--brand-input-bg)] hover:bg-[var(--brand-card-border)] rounded-md">
            <ChevronRight size={18} />
          </button>
          <span className="ml-2 text-[var(--brand-text-secondary)] text-xs md:text-sm sm:hidden">
            {format(startDate, 'M/d')} — {format(addDays(startDate, days - 1), 'M/d')}
          </span>
          <span className="ml-2 text-[var(--brand-text-secondary)] text-xs md:text-sm hidden sm:inline">
            {format(startDate, 'MMM d')} — {format(addDays(startDate, days - 1), 'MMM d, yyyy')}
          </span>
        </div>

        <div className={clsx('flex items-center gap-2', attendedEnabled && 'flex-wrap')}>
          {dragUI.active && <span className="text-xs text-[var(--brand-primary)] mr-2 hidden md:inline">{dragUI.label}</span>}
          {attendedEnabled && <AddVisitControl />}
          <div className="hidden md:flex items-center gap-2">
            <button aria-label={t('planner.zoom_out')}
              onClick={() => setSlotWidth(w => Math.max(ZOOM_MIN, w - 5))}
              disabled={slotWidth <= ZOOM_MIN}
              className={clsx("p-1.5 md:p-2 rounded-md", slotWidth <= ZOOM_MIN ? "bg-[var(--brand-card-bg)] text-[var(--brand-text-muted)] cursor-not-allowed" : "bg-[var(--brand-input-bg)] hover:bg-[var(--brand-card-border)]")}
            >
              <ZoomOut size={16} />
            </button>
            <span className="text-xs text-[var(--brand-text-muted)] tabular-nums w-6 text-center">{Math.round(((slotWidth - ZOOM_MIN) / (ZOOM_MAX - ZOOM_MIN)) * 100)}%</span>
            <button aria-label={t('planner.zoom_in')}
              onClick={() => setSlotWidth(w => Math.min(ZOOM_MAX, w + 5))}
              disabled={slotWidth >= ZOOM_MAX}
              className={clsx("p-1.5 md:p-2 rounded-md", slotWidth >= ZOOM_MAX ? "bg-[var(--brand-card-bg)] text-[var(--brand-text-muted)] cursor-not-allowed" : "bg-[var(--brand-input-bg)] hover:bg-[var(--brand-card-border)]")}
            >
              <ZoomIn size={16} />
            </button>
          </div>
          <select aria-label={t('planner.days_shown')} value={days} onChange={(e) => setDays(Number(e.target.value))} className="bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-2 py-1.5 text-sm">
            <option value={3}>{t('lane.days', { count: 3 })}</option>
            <option value={7}>{t('planner.week')}</option>
            <option value={14}>{t('planner.fortnight')}</option>
          </select>
        </div>
      </div>

      {timelineData && !timelineData.slots?.some(slot => !slot.is_setup &&
        +parseUTC(slot.start) < rangeEndMs && +parseUTC(slot.end) > rangeStartMs) && <WaitingJobs />}

      {/* Mobile chronological list (<md) */}
      <div ref={mobileListRef} className="flex-1 overflow-auto md:hidden">
        {isLoading ? (
          <PageState kind="loading" className="flex items-center justify-center h-64 text-[var(--brand-text-muted)] text-sm">{t('common.loading')}</PageState>
        ) : (
          <>
          {timelineData?.reservations_enabled && printersData?.map(printer => <ReservationLane key={printer.id} list
            printer={printer} data={timelineData} start={+startDate} end={+startDate + days * 86400000} />)}
          <MobileTimelineList
            attendedEnabled={attendedEnabled}
            slots={timelineData?.slots}
            printersData={printersData}
            onSelectBlock={block => detail.open(block, mobileListRef.current)}
          /></>
        )}
      </div>

      {/* Desktop Gantt chart (md+) */}
      <div className="hidden md:flex flex-1 overflow-auto relative isolate" ref={scrollAreaRef}>
        {isLoading ? (
          <PageState kind="loading" className="flex items-center justify-center h-64 text-[var(--brand-text-muted)] text-sm w-full">{t('common.loading')}</PageState>
        ) : (!timelineData?.slots?.length && !printersData?.length) ? (
          <div className="flex flex-col items-center justify-center h-64 text-[var(--brand-text-muted)] gap-3 w-full">
            <CalendarX2 size={32} className="text-[var(--brand-text-muted)]" />
            <p className="text-sm">{t('dashboard.none')}</p>
            <button onClick={() => navigate('/jobs')} className="text-sm text-[var(--brand-primary)] hover:text-[var(--brand-primary)]/80 transition-colors">{t('planner.go_to_jobs')}</button>
          </div>
        ) : (
          <div className="min-w-max self-start">
            <TimelineDateHeader startDate={startDate} days={days} slotWidth={slotWidth} zone={calendarZone} />
            <TimelineHeader startDate={startDate} days={days} slotWidth={slotWidth} zone={calendarZone} />

            <div className="relative">
              <NowIndicator startDate={startDate} slotWidth={slotWidth} />

              {printersData?.map((printer) => {
                const slots = slotsByPrinter[printer.id] || []
                const jobBlocks = slots.map((slot) => {
                  const startMinutes = differenceInMinutes(parseUTC(slot.start), startDate)
                  const endMinutes = differenceInMinutes(parseUTC(slot.end), startDate)
                  const startSlot = Math.floor(startMinutes / SLOT_MINUTES)
                  const duration = Math.ceil((endMinutes - startMinutes) / SLOT_MINUTES)
                  return {
                    ...slot,
                    left: startSlot * slotWidth,
                    width: Math.max(duration * slotWidth - 2, slotWidth - 2),
                  }
                })

                const showPreview = dragUI.active && dragUI.printerId === printer.id

                return (
                  <div
                    key={printer.id}
                    className={clsx("flex border-b border-[var(--brand-card-border)] relative", dragUI.active && "bg-[var(--brand-primary)]/5")}
                    style={{ height: ROW_HEIGHT + (timelineData?.reservations_enabled ? 20 : 0) }}
                  >
                    <div className="shrink-0 sticky left-0 z-40 bg-[var(--brand-content-bg)] border-r border-[var(--brand-card-border)] px-3 py-2 flex items-center" style={{ width: PRINTER_COL_WIDTH }}>
                      <div className="font-medium text-sm truncate">{printer.nickname || printer.name}</div>
                    </div>

                    <div className="flex-1 relative overflow-hidden bg-[var(--brand-card-bg)]/50 timeline-grid" data-printer-id={printer.id}>
                      <div className="absolute inset-0 flex pointer-events-none">
                        {Array.from({ length: totalSlots }).map((_, i) => (
                          <div
                            key={i}
                            className={clsx('shrink-0 border-r border-[var(--chart-grid)]', i % 96 === 0 && 'border-l border-l-[var(--chart-grid)]')}
                            style={{ width: slotWidth }}
                          />
                        ))}
                      </div>

                      {bandsFor(printer.id).map((band, idx) => (
                        <div
                          key={`${band.kind}-${idx}`}
                          data-testid={`${band.kind}-band`}
                          aria-hidden="true"
                          className="absolute top-0 bottom-0 pointer-events-none bg-black/25 border-x border-[var(--brand-card-border)]/40"
                          style={{ left: band.left, width: band.width, zIndex: 2 }}
                        />
                      ))}

                      {timelineData?.reservations_enabled && <ReservationLane data={timelineData} printer={printer}
                        start={+startDate} end={+startDate + days * 86400000} />}
                      {showPreview && (
                        <div
                          className="absolute top-1 bottom-1 rounded-md bg-[var(--brand-primary)]/50 border-2 border-[var(--brand-primary)] z-30 flex items-center justify-center"
                          style={{ left: dragUI.left, width: dragUI.width }}
                        >
                          <span className="text-xs font-bold text-white bg-[var(--brand-primary)] px-2 py-1 rounded-md">{dragUI.label}</span>
                        </div>
                      )}

                      {jobBlocks.map((block) => {
                        // Dragging is the RBAC action timeline.move (the server enforces the same permission).
                        const canDrag = canMove && movableStatus(block.status)
                        const Block = block.is_setup ? 'div' : 'button'
                        const isDragging = dragUI.active && dragUI.jobId === block.job_id
                        return (
                          <Block
                            key={slotKey(block)}
                            data-timeline-job={block.is_setup ? undefined : block.job_id}
                            data-deadline-state={block.deadline_state || undefined}
                            onMouseDown={canDrag ? (e) => handleJobMouseDown(e, block) : undefined}
                            onTouchStart={canDrag ? (e) => handleJobTouchStart(e, block) : undefined}
                            onClick={block.is_setup ? undefined : e => { if (!canDrag || e.detail === 0) detail.open(block, scrollAreaRef.current) }}
                            className={clsx(
                              'absolute top-1 bottom-1 rounded-md px-2 py-1 overflow-hidden select-none',
                              block.is_setup ? 'bg-amber-700/50' : statusColors[block.status],
                              block.deadline_state === 'late' && 'ring-2 ring-red-400',
                              block.deadline_state === 'tight' && 'ring-2 ring-amber-300',
                              canDrag ? 'cursor-grab' : !block.is_setup ? 'cursor-pointer' : '',
                              isDragging && 'opacity-30'
                            )}
                            style={{ left: block.left, width: block.width, bottom: timelineData?.reservations_enabled ? 24 : undefined, zIndex: isDragging ? 5 : 10 }}
                          >
                            <span className="flex items-center gap-1">
                              {canDrag && <GripVertical size={12} className="text-white/50" />}
                              <span className="text-xs font-medium truncate text-white/90">
                                {block.is_setup ? t('planner.setup') : displayName(block, t('common.unnamed_print'))}
                              </span>
                              {block.deadline_state === 'late' && (
                                <span className="ml-auto shrink-0 rounded bg-red-900/80 px-1 text-[10px] font-semibold text-red-200">{t('jobs.late')}</span>
                              )}
                              {block.deadline_state === 'tight' && (
                                <span className="ml-auto shrink-0 rounded bg-amber-900/50 px-1 text-[10px] font-semibold text-amber-200">{t('jobs.tight')}</span>
                              )}
                            </span>
                          </Block>
                        )
                      })}
                    </div>
                  </div>
                )
              })}
            </div>
          </div>
        )}
      </div>

      {/* Status legend (desktop only — mobile uses StatusBadge) */}
      <div className="hidden md:flex p-2 md:p-4 border-t border-[var(--brand-card-border)] bg-[var(--brand-content-bg)] items-center gap-3 md:gap-6 flex-wrap">
        <span className="text-xs md:text-sm text-[var(--brand-text-muted)]">{t('planner.status')}</span>
        {Object.entries(statusColors).map(([status, color]) => (
          <div key={status} className="flex items-center gap-1.5">
            <div className={clsx('w-2.5 h-2.5 md:w-3 md:h-3 rounded-md', color)} />
            <span className="text-xs md:text-sm text-[var(--brand-text-secondary)] capitalize">{jobStatusLabel(status, t)}</span>
          </div>
        ))}
        {attendedEnabled && (
          <div className="flex items-center gap-1.5">
            <div className="w-2.5 h-2.5 md:w-3 md:h-3 rounded-md bg-black/35 border border-[var(--brand-card-border)]" />
            <span className="text-xs md:text-sm text-[var(--brand-text-secondary)]">{t('planner.unattended')}</span>
          </div>
        )}
        {!!timelineData?.unavailable?.length && (
          <div className="flex items-center gap-1.5">
            <div className="w-2.5 h-2.5 md:w-3 md:h-3 rounded-md bg-black/35 border border-[var(--brand-card-border)]" />
            <span className="text-xs md:text-sm text-[var(--brand-text-secondary)]">{t('availability.outside')}</span>
          </div>
        )}
      </div>

      {/* Detail Drawer */}
      <DetailDrawer
        open={!!selectedBlock}
        onClose={detail.close}
        title={selectedBlock ? displayName(selectedBlock, t('common.unnamed_print')) : t('planner.job_details')}
      >
        {selectedBlock && <BlockDetail block={selectedBlock} printers={printersData} onMoved={detail.onMoved} attendedEnabled={attendedEnabled} />}
      </DetailDrawer>
    </div>
  )
}
