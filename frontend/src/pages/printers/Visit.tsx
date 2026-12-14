import type { ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { CalendarClock, RefreshCw } from 'lucide-react'
import { nextVisit, type NextVisit, type VisitRow } from '../../api/visits'
import { Button, Card, PageHeader } from '../../components/ui'
import PlateCleared from '../../components/printers/PlateCleared'
import StartNextPanel from '../../components/printers/StartNextPanel'
import { useMediaQuery } from '../../hooks/useMediaQuery'
import { canDo } from '../../permissions'
import { formatHours, materialLabel, parseServerDate } from '../../utils/shared'

const states = {
  ready_now: 'Idle',
  finishes_before_visit: 'Finishes before the visit',
  finishes_during_visit: 'Finishes during the visit',
  still_printing: 'Still printing',
  offline: 'Offline',
  on_hold: 'On hold',
}

function time(value: string) {
  return parseServerDate(value).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })
}

// Uncontrolled ticks live only for this line of this visit, including across list refreshes.
function Task({ phone, children }: { phone: boolean; children: ReactNode }) {
  if (!phone) return <div>{children}</div>
  return <label className="flex min-h-11 items-center gap-3">
    <input type="checkbox" className="size-5 shrink-0 peer" />
    <span className="min-w-0 peer-checked:line-through">{children}</span>
  </label>
}

function PrinterCard({ row, check, phone }: { row: VisitRow; check?: NextVisit['unknown'][number]; phone: boolean }) {
  const { printer, next_job: job, clear_plate: plate } = row
  return <Card className="space-y-3">
    <div className="flex flex-wrap items-baseline justify-between gap-2">
      <h2 className="font-display text-lg font-semibold">{printer.name}</h2>
      <p className="text-[var(--brand-text-secondary)]">{states[row.state]}{row.finishes_at && <> · {time(row.finishes_at)}</>}</p>
    </div>
    {phone && plate.needed && <Task phone key={plate.last_print_ended_at}>Clear the plate on {printer.name}</Task>}
    {(row.state === 'finishes_before_visit' || row.state === 'finishes_during_visit') &&
      <Task phone={phone}>Clear the plate when this print finishes.</Task>}
    <PlateCleared printer={{ ...printer, nickname: null, plate_clear: plate, wait_for_plate_clear: plate.has_waiting_job }} />
    {job ? <div className="space-y-2" key={job.id}>
      {check && <Task phone={phone}>{check.reason}
        {check.required.map((item, index) => <span className="block font-medium" key={index}>
          {item.material ? materialLabel(item.material) : 'Unknown material'} · {item.color || 'Unknown color'}
        </span>)}
      </Task>}
      {row.load.map((item, i) => <Task key={[item.slot, item.material, item.color, i].join('-')} phone={phone}>
        Load {materialLabel(item.material)} {item.color} in slot {item.slot}
      </Task>)}
      {row.filament === 'no_change' && <p>No filament change needed.</p>}
      <Task phone={phone}>
        <strong>Next job · {job.name}</strong>{job.duration_hours != null && <> · {formatHours(job.duration_hours)}</>}
        <span className="block text-[var(--brand-text-secondary)]">{job.reason}</span>
        {job.ends_at && <span className="block">Estimated finish · {time(job.ends_at)}
          {job.ends_before_following_visit === true && ' · Before the following visit'}
          {job.ends_before_following_visit === false && ' · At or after the following visit'}
        </span>}
      </Task>
      {!phone && row.state === 'ready_now' && canDo('jobs.start') &&
        <StartNextPanel printerId={printer.id} visitJobId={job.id} />}
    </div> : <p>{row.reason}</p>}
  </Card>
}

export default function Visit() {
  const phone = useMediaQuery('(pointer: coarse)') && Math.min(window.screen.width, window.screen.height) < 600
  const { data, isError, isFetching, refetch } = useQuery({
    queryKey: ['next-visit'], queryFn: nextVisit, refetchInterval: 60000,
  })
  const visit = data?.visit
  const checks = new Map(data?.unknown.map(item => [item.printer.id, item]))
  return <div className="mx-auto max-w-4xl space-y-4 p-4 text-sm [overflow-wrap:anywhere] md:p-6">
    <PageHeader icon={CalendarClock} title={visit?.active ? 'Current visit' : 'Next visit'}
      subtitle={visit ? [time(visit.start), visit.end && time(visit.end)].filter(Boolean).join(' – ') : undefined}>
      <Button variant="secondary" icon={RefreshCw} disabled={isFetching} onClick={() => void refetch()}>Refresh</Button>
    </PageHeader>
    {phone && <p className="text-[var(--brand-text-secondary)]">Start and manage prints on an iPad or in the web app.</p>}
    {isError ? <p role="alert">Could not load the visit list. Try refreshing.</p>
      : !data ? <p role="status">Loading visit list…</p>
      : !visit ? <Card>{data.reason} {phone
        ? 'On an iPad or computer, go to Settings, then General, then Attended hours.'
        : <Link className="underline" to="/settings?tab=general#settings-attended-hours">Open attended hours</Link>}</Card>
      : <div key={visit.start} className="space-y-4">
        <Card className="space-y-2">
          <h2 className="font-display text-lg font-semibold">Bring</h2>
          {phone && <p>Check marks are only for this page. Use Plate cleared to confirm a cleared plate.</p>}
          {!data.bring.length && <p>No confirmed filament changes.</p>}
          {data.bring.map(item => <Task key={[item.material, item.color, item.slots, ...item.printers].join('-')} phone={phone}>
            <strong>{materialLabel(item.material)} {item.color}</strong> · {item.slots} {item.slots === 1 ? 'slot' : 'slots'}
            {item.stock_g !== undefined && (item.stock_g === null ? ' · Stock unknown' : ` · ${item.stock_g.toLocaleString()} g on hand`)}
            <span className="block text-[var(--brand-text-secondary)]">{item.printers.join(', ')}</span>
          </Task>)}
          {!!data.unknown.length && <p>Check filament at {data.unknown.map(item => item.printer.name).join(', ')}.</p>}
        </Card>
        {data.following_visit_start && <p>Following visit · {time(data.following_visit_start)}</p>}
        {!data.printers.length && <p>No printers to show.</p>}
        {data.printers.map(row => <PrinterCard key={row.printer.id} row={row} check={checks.get(row.printer.id)} phone={phone} />)}
      </div>}
  </div>
}
