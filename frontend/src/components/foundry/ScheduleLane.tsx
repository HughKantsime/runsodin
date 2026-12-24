import WaitingJobs from '../jobs/WaitingJobs'
import { useTranslation } from '../../contexts/I18nContext'
import { farmDayBreaks } from '../../utils/farmTime'
import ReservationLane from '../jobs/ReservationLane'
import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties } from 'react'
import { createPortal } from 'react-dom'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { timeline } from '../../api'
import type { Printer, PrintJob, Job, TimelineSlot, TimelineResponse } from '../../types'
import { isPausedState, isPrintingState, parseServerDate } from '../../utils/shared'
import { displayName } from '../../utils/displayName'
import { number, utc, useNow, useFloorData, state } from './data'
import DetailDrawer from '../shared/DetailDrawer'
import { useTimelineDetail } from '../jobs/useTimelineDetail'
import { movableStatus } from '../jobs/TimelineMove'
import { useScheduleDrag } from './useScheduleDrag'
import BlockDetail from '../jobs/TimelineJobDetail'
import AddVisitControl from '../jobs/AddVisitControl'
import { timelineBands, type TimelineBand } from '../../utils/attendedHours'

export type LaneBlock = { key: string; name: string; start?: number; end?: number; kind: 'printing' | 'queued' | 'waiting'; slot?: TimelineSlot; deadlineState?: 'late' | 'tight' | null }
export function laneBlocks(printer: Printer, slots: TimelineSlot[], prints: PrintJob[], queue: Job[], now: number, unnamed?: string): LaneBlock[] {
  const blocks: LaneBlock[] = []
  const live = prints.filter(j => j.printer_id === printer.id && j.status === 'running').sort((a, b) => b.id - a.id)[0]
  for (const slot of slots.filter(s => s.printer_id === printer.id && !s.is_setup && ['printing', 'scheduled', 'pending', 'paused'].includes(s.status || ''))) {
    if (live && (slot.mqtt_job_id === live.id || slot.job_id != null && slot.job_id === live.scheduled_job_id)) continue
    const queuedJob = queue.find(j => j.id === slot.job_id)
    const held = queuedJob?.hold
    const deadlineState = slot.deadline_state
    blocks.push({ key: `slot-${slot.job_id}-${slot.mqtt_job_id}-${slot.start}`, name: displayName(slot, unnamed), start: utc(slot.start), end: utc(slot.end), kind: held || slot.status === 'paused' ? 'waiting' : slot.status === 'printing' ? 'printing' : 'queued', slot, deadlineState })
  }
  if (live && (isPrintingState(printer) || isPausedState(printer))) {
    const waiting = isPausedState(printer)
    const jobSlot = live.scheduled_job_id == null ? undefined : slots.find(s =>
      s.printer_id === printer.id && s.job_id === live.scheduled_job_id)
    const linkedSlot = jobSlot ?? slots.find(s => s.printer_id === printer.id && s.mqtt_job_id === live.id)
    const liveQueueJob = queue.find(j => j.id === live.scheduled_job_id)
    // Pauses have no known finish. Do not give the waiting period a made-up width.
    blocks.push({ key: `live-${live.id}`, name: displayName(live, unnamed), kind: waiting ? 'waiting' : 'printing', start: now,
      end: !waiting && number(live.remaining_minutes) && live.remaining_minutes > 0 ? now + live.remaining_minutes * 60000 : undefined,
      deadlineState: linkedSlot ? linkedSlot.deadline_state : liveQueueJob?.deadline_state })
  }
  for (const job of queue.filter(j => (j.printer_id ?? j.pinned_printer_id) === printer.id && ['pending', 'scheduled'].includes(j.status))) {
    if (slots.some(s => s.job_id === job.id)) continue
    const start = utc(job.scheduled_start), end = utc(job.scheduled_end)
    const slot: TimelineSlot | undefined = number(start) && number(end) && end > start ? {
      start: job.scheduled_start!, end: job.scheduled_end!, printer_id: printer.id, printer_name: printer.nickname || printer.name,
      job_id: job.id, item_name: job.item_name, display_name: job.display_name, status: job.status, mqtt_job_id: null, is_setup: false, colors: job.colors_list,
      finish_attended: job.finish_attended, ready_at: job.ready_at, deadline_state: job.deadline_state,
    } : undefined
    blocks.push({ key: `queue-${job.id}`, name: displayName(job, unnamed), kind: job.hold ? 'waiting' : 'queued', start, end, slot, deadlineState: job.deadline_state })
  }
  return blocks
}
const hasTime = (b: LaneBlock) => number(b.start) && number(b.end) && b.end > b.start!
/** Pointer reach belongs to the lane; keyboard buttons keep their true geometry. */
export function layoutLane(blocks: LaneBlock[], start: number, hours: number, trackWidth: number) {
  const width = Math.max(44, trackWidth)
  const end = start + hours * 3600000
  const timed = blocks.filter(b => hasTime(b) && b.end! > start && b.start! < end)
  const unknown = blocks.filter(b => !hasTime(b))
  const groups = timed.map(block => ({
    left: (Math.max(start, block.start!) - start) / (end - start) * width,
    right: (Math.min(end, block.end!) - start) / (end - start) * width,
    blocks: [block], unknown: false,
  })).sort((a, b) => a.left - b.left)
  // The undated pocket has its own column before the shared time origin.
  if (unknown.length) groups.unshift({ left: 0, right: 148, unknown: true, blocks: unknown })
  return groups.map(group => ({ ...group, row: 0, left: group.left / width * 100,
    width: (group.right - group.left) / width * 100, pixels: group.right - group.left }))
}
/** Distances are measured from the drawn interval, with time order breaking ties. */
export function jobsWithinReach(groups: ReturnType<typeof layoutLane>, x: number, trackWidth: number): LaneBlock[] {
  return groups.filter(group => !group.unknown).map(group => {
    const left = group.left / 100 * Math.max(44, trackWidth)
    return { group, distance: Math.max(left - x, x - left - group.pixels, 0) }
  }).filter(({ distance }) => distance <= 22).sort((a, b) => a.distance - b.distance)
    .flatMap(({ group }) => group.blocks)
}

export function ScheduleLane({ printer, blocks, start, hours = 12, bands = [], calendar, onSelect, drag }: {
  calendar?: TimelineResponse; bands?: TimelineBand[]; printer: Printer; blocks: LaneBlock[]; start: number; hours?: number
  onSelect?: (slot: TimelineSlot) => void; drag?: ReturnType<typeof useScheduleDrag>
}) {
  const { t, formatLocale } = useTranslation()
  function blockDescription(block: LaneBlock) {
    const timing = hasTime(block)
      ? `${parseServerDate(block.start).toLocaleString(formatLocale)} – ${parseServerDate(block.end).toLocaleString(formatLocale)}` : t('lane.unset')
    const deadline = block.deadlineState === 'late' ? t('lane.late') : block.deadlineState === 'tight' ? t('lane.tight') : ''
    const kind = block.kind === 'waiting' ? t('lane.wait') : block.kind === 'printing' ? t('lane.printing') : t('lane.queued')
    return [block.name, kind, deadline, timing].filter(Boolean).join(' · ')
  }
  const track = useRef<HTMLDivElement>(null)
  const [width, setWidth] = useState(300)
  const [selected, setSelected] = useState<LaneBlock[]>([])
  const [reachable, setReachable] = useState(false)
  useEffect(() => {
    if (!track.current || typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(([entry]) => { if (entry.contentRect.width) setWidth(entry.contentRect.width) })
    observer.observe(track.current)
    return () => observer.disconnect()
  }, [])
  const name = printer.nickname || printer.name
  const groups = layoutLane(blocks, start, hours, width)
  const status = [printer.maintenance?.state === 'hold' ? t('lane.hold') : '', state(printer) === 'offline' ? t('printers.offline') : ''].filter(Boolean).join(' · ')
  const offset = status ? 24 : 0
  const preview = drag?.preview?.printerId === printer.id ? drag.preview : null
  const open = (jobs: LaneBlock[]) => {
    if (jobs.length === 1 && jobs[0].slot && onSelect) onSelect(jobs[0].slot)
    else if (jobs.length) setSelected(jobs)
  }
  const atPointer = (clientX: number) => jobsWithinReach(groups, clientX - track.current!.getBoundingClientRect().left, width)
  const renderTarget = (group: ReturnType<typeof layoutLane>[number]) => {
    const block = group.blocks[0]
    const jobId = block.slot?.job_id
    const canDrag = drag?.enabled && !group.unknown && jobId != null && movableStatus(block.slot.status)
    const countLabel = t('lane.jobs', { count: group.blocks.length })
    const description = `${group.blocks.length > 1 ? `${countLabel} · ` : ''}${group.blocks.map(blockDescription).join('\n')}`
    return <button type="button" key={group.blocks.map(b => b.key).join('-')} className={group.unknown ? 'f-lane-hit f-lane-unknown' : 'f-lane-block'}
      data-timeline-job={group.unknown ? undefined : block.slot?.job_id}
      data-kind={group.unknown ? undefined : block.kind}
      data-deadline={group.unknown ? undefined : (block.deadlineState || undefined)}
      title={description} aria-label={description}
      aria-describedby={canDrag ? drag.helpId : undefined}
      data-movable={canDrag || undefined}
      onPointerDown={canDrag ? event => drag.begin(event, jobId, block.end - block.start) : undefined}
      style={{ left: group.unknown ? 0 : `${group.left}%`, width: group.unknown ? 'var(--unknown-width)' : `${group.width}%`, top: offset + 2, '--bar-pixels': `${group.pixels}px` } as CSSProperties}
      onClick={event => {
        // Native keyboard/assistive activation has no pointer click count.
        if (group.unknown || event.detail === 0) { event.stopPropagation(); open(group.blocks) }
      }}>
      {group.unknown ? <span className="f-lane-pocket f-time-unset">
        <span className="f-lane-pocket-size" aria-hidden="true">{group.blocks.length > 1 ? `${countLabel} · ` : ''}{t('lane.unset')}</span>
        {group.blocks.length > 1 && <span className="f-lane-pocket-count">{countLabel} · </span>}{t('lane.unset')}</span>
        : <LaneLabel label={group.blocks.length > 1 ? countLabel : block.name} />}
    </button>
  }
  return <div className="f-lane" style={groups.some(g => g.unknown) ? { '--unknown-width': 'var(--schedule-unknown-width, 148px)' } as CSSProperties : undefined}><Link className="f-lane-name" title={name} to={`/printers/${printer.id}`}>{name}</Link>
    <div className="f-lane-track" style={{ height: offset + 52 + (calendar?.reservations_enabled ? 20 : 0) }}>
      {status && <span className="f-lane-status">{status}</span>}
      {groups.filter(g => g.unknown).map(renderTarget)}
      <div ref={track} className="f-lane-timed" data-printer-id={printer.id} style={{ cursor: reachable ? 'pointer' : 'default' }}
        onClick={event => open(atPointer(event.clientX))}
        onPointerMove={event => setReachable(atPointer(event.clientX).length > 0)}
        onPointerLeave={() => setReachable(false)}>
        {bands.map((band, idx) => <div key={`${band.kind}-${idx}`} data-testid={`${band.kind}-band`} className="f-unattended-band" style={{ left: `${band.left}%`, width: `${band.width}%` }} />)}
        {groups.filter(g => !g.unknown).map(renderTarget)}
        {preview && <div className="f-lane-preview" aria-hidden="true" style={{ top: offset + 2, left: `${preview.left}%`, width: `${preview.width}%` }}>
          <time dateTime={preview.time.toISOString()} style={preview.left > 50 ? { right: 0 } : { left: 0 }}>
            {preview.time.toLocaleString(formatLocale, { timeZone: calendar?.reservations_enabled ? calendar.farm_timezone : undefined,
              month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })}
          </time>
        </div>}
        {calendar?.reservations_enabled && <ReservationLane data={calendar} printer={printer} start={start} end={start + hours * 3600000} />}
      </div>
    </div>
    {selected.length > 0 && createPortal(<DetailDrawer open onClose={() => setSelected([])} title={t('lane.schedule', { name })}>
      <ul className="f-lane-details">{selected.map(block => <li key={block.key}><p>{blockDescription(block)}</p>
        {block.slot && onSelect && <button type="button" className="f-button" onClick={() => { setSelected([]); onSelect(block.slot!) }}>{t('lane.open')}</button>}
      </li>)}</ul>
    </DetailDrawer>, document.body)}
  </div>
}
/** Let CSS ellipsize partial names; hide text when even a short fragment cannot fit. */
function LaneLabel({ label }: { label: string }) {
  const ref = useRef<HTMLSpanElement>(null)
  const [fits, setFits] = useState(false)
  useEffect(() => {
    const element = ref.current
    const bar = element?.parentElement
    if (!element || !bar) return
    let active = true
    const measure = () => {
      if (!active) return
      const style = getComputedStyle(bar)
      const labelStyle = getComputedStyle(element)
      const labelPadding = (parseFloat(labelStyle.paddingLeft) || 0) + (parseFloat(labelStyle.paddingRight) || 0)
      const available = bar.clientWidth - (parseFloat(style.paddingLeft) || 0) - (parseFloat(style.paddingRight) || 0) - 2
      setFits(element.scrollWidth <= available || available - labelPadding >= 36)
    }
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure)
    observer?.observe(bar)
    observer?.observe(element)
    void document.fonts?.ready.then(measure)
    measure()
    return () => { active = false; observer?.disconnect() }
  }, [label])
  return <span className="f-lane-label" ref={ref} aria-hidden="true" style={{ visibility: fits ? 'visible' : 'hidden' }}>{label}</span>
}
const ranges = [12, 24, 72, 168]
const rangeKey = 'odin-foundry-timeline-hours'
function savedHours() {
  try {
    const hours = Number(localStorage.getItem(rangeKey))
    return ranges.includes(hours) ? hours : 12
  } catch { return 12 }
}
function midnightTicks(start: number, hours: number, zone?: string) {
  if (zone) return farmDayBreaks(start, start + hours * 3600000, zone)
  const ticks: number[] = []
  const day = new Date(start)
  day.setHours(24, 0, 0, 0)
  while (day.getTime() < start + hours * 3600000) {
    ticks.push(day.getTime())
    day.setDate(day.getDate() + 1)
  }
  return ticks
}
function TimeAxis({ start, hours, zone }: { start: number; hours: number; zone?: string }) {
  const { formatLocale } = useTranslation()
  const dates = [start, ...midnightTicks(start, hours, zone)]
  const ticks = Array.from({ length: 5 }, (_, i) => start + i * hours / 4 * 3600000)
  return <div className="f-time-axis f-mono"><span>{zone}</span><div className="f-time-labels">
    {hours > 12 && <div className="f-date-line">{dates.map((date, i) => <time key={date} dateTime={new Date(date).toISOString()}
      style={{ '--date-left': `${(date - start) / (hours * 3600000) * 100}%`, top: i % 2 ? 24 : 0 } as CSSProperties}>
      {hours > 24 && `${new Date(date).toLocaleDateString(formatLocale, { timeZone: zone, weekday: 'short' })} `}{new Date(date).toLocaleDateString(formatLocale, { timeZone: zone, month: 'short', day: 'numeric' })}
    </time>)}</div>}
    {hours <= 24 && <div className="f-hour-line">{ticks.map((tick, i) => <time key={tick} dateTime={new Date(tick).toISOString()} style={{ left: `${i * 25}%` }}>{new Date(tick).toLocaleTimeString(formatLocale, { timeZone: zone, hour: '2-digit', minute: '2-digit', hour12: false })}</time>)}</div>}
  </div></div>
}
export function Schedule({ printers, prints = [], queue = [], now, rangeControl = false }: { printers: Printer[]; prints?: PrintJob[]; queue?: Job[]; now: number; rangeControl?: boolean }) {
  const { t } = useTranslation()
  const chart = useRef<HTMLDivElement>(null)
  const [pocketWidth, setPocketWidth] = useState(148)
  const detail = useTimelineDetail()
  const selected = detail.selected
  const [range, setRange] = useState(savedHours)
  const hours = rangeControl ? range : 12
  const title = hours <= 24 ? t('lane.next_hours', { count: hours }) : t('lane.next_days', { count: hours / 24 })
  const startDate = new Date(now)
  startDate.setMinutes(0, 0, 0)
  const start = startDate.getTime()
  const drag = useScheduleDrag(chart, rangeControl, start, hours)
  const query = useQuery({ queryKey: ['timeline', 'foundry', start, hours], queryFn: () => timeline.get(new Date(start).toISOString(), hours / 24), refetchInterval: 30000 })
  const zone = rangeControl && query.data?.reservations_enabled ? query.data.farm_timezone : undefined
  const attendedEnabled = query.data?.attended_hours_enabled === true
  const bandsFor = timelineBands(query.data, start, start + hours * 3600000, 100)
  const lanes = printers.map(printer => ({ printer, blocks: laneBlocks(printer, query.data?.slots || [], prints, queue, now, t('common.unnamed_print')) }))
  const unknownCount = Math.max(0, ...lanes.map(lane => lane.blocks.filter(block => !hasTime(block)).length))
  const unknownWidth = unknownCount ? `min(${pocketWidth}px, var(--unknown-cap, 148px))` : '0px'
  useLayoutEffect(() => {
    const labels = [...(chart.current?.querySelectorAll<HTMLElement>('.f-lane-pocket-size') || [])]
    if (!labels.length) return
    const measure = () => {
      const width = Math.max(...labels.map(label => label.getBoundingClientRect().width))
      if (width) setPocketWidth(Math.min(148, Math.ceil(width) + 10)) // label, padding and border
    }
    measure()
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure)
    labels.forEach(label => observer?.observe(label))
    return () => observer?.disconnect()
  }, [unknownCount, query.isLoading, query.isError, t])
  return <section className="f-schedule" aria-label={title}><div className="f-row"><h2>{title}</h2>{rangeControl && attendedEnabled && <AddVisitControl foundry />}<Link to="/jobs">{t('jobs.title')}</Link></div>
    {rangeControl && <label className="f-schedule-range">{t('lane.show')} <select aria-label={t('lane.range')} value={hours} onChange={event => {
      const value = Number(event.target.value)
      setRange(value)
      try { localStorage.setItem(rangeKey, String(value)) } catch { /* Storage can be unavailable. */ }
    }}>{ranges.map(range => <option key={range} value={range}>{range <= 24 ? t('lane.hours', { count: range }) : t('lane.days', { count: range / 24 })}</option>)}</select></label>}
    {query.isError ? <p role="alert">{t('lane.error')} <button onClick={() => query.refetch()}>{t('common.retry')}</button></p> : query.isLoading ? <p role="status">{t('lane.loading')}</p> : <>
      {rangeControl && query.data && !lanes.some(lane => lane.blocks.some(block =>
        hasTime(block) && block.start < start + hours * 3600000 && block.end > start)) && <WaitingJobs />}
      <div className="f-schedule-scroll" role="region" aria-label={t('lane.title')} tabIndex={0}><div ref={chart} {...drag.handlers} className="f-schedule-chart" style={{ '--unknown-width': unknownWidth, '--schedule-unknown-width': unknownWidth } as CSSProperties}>
        {drag.enabled && <span className="sr-only" id={drag.helpId}>{t('planner.drag_help')}</span>}
        <TimeAxis start={start} hours={hours} zone={zone} />
        <div className="f-schedule-lanes">
          <div className="f-now-track" aria-hidden="true">
            {hours > 24 && midnightTicks(start, hours, zone).map(tick => <div key={tick} className="f-day-grid-line" data-time={new Date(tick).toISOString()} style={{ left: `${(tick - start) / (hours * 3600000) * 100}%` }} />)}
            <div className="f-now-line" style={{ left: `${(now - start) / (hours * 3600000) * 100}%` }}><span>{t('lane.now')}</span></div>
          </div>
          {lanes.map(({ printer, blocks }) => <ScheduleLane key={printer.id} printer={printer} blocks={blocks} drag={drag} calendar={rangeControl ? query.data : undefined} start={start} hours={hours} bands={bandsFor(printer.id)} onSelect={block => detail.open(block, chart.current)} />)}
        </div>
      </div></div>{!printers.length && <p>{t('floor.empty')}</p>}
    </>}
    <p className="f-legend"><span>{t('lane.legend')}{attendedEnabled ? ` · ${t('lane.unattended')}` : ''}{query.data?.unavailable?.length ? ` · ${t('availability.outside')}` : ''}</span>{unknownCount > 0 && !query.isLoading && !query.isError && <> · <span className="f-time-unset">{t('lane.unset')}</span></>}</p>
    <DetailDrawer open={!!selected} onClose={detail.close} title={selected ? displayName(selected, t('common.unnamed_print')) : t('lane.details')}>{selected && <BlockDetail block={selected} printers={printers} onMoved={detail.onMoved} attendedEnabled={attendedEnabled} />}</DetailDrawer>
  </section>
}
export function FoundryTimeline() {
  const { t } = useTranslation()
  const { fleet, prints, queue } = useFloorData()
  const now = useNow()
  return <div className="f-page"><div className="f-row"><h1>{t('nav.timeline')}</h1><Link className="f-primary" to="/jobs">{t('floor.schedule')}</Link></div><Schedule printers={fleet.data || []} prints={prints.data} queue={queue.data} now={now} rangeControl /></div>
}
