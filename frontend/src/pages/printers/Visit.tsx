import { useTranslation } from '../../contexts/I18nContext'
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

function time(value: string, locale?: string) {
  return parseServerDate(value).toLocaleString(locale, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })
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
  const { t, formatLocale } = useTranslation()
  const states = {
    ready_now: t('printers.idle'),
    finishes_before_visit: t('service.finishes_before_the_visit'),
    finishes_during_visit: t('service.finishes_during_the_visit'),
    still_printing: t('service.still_printing'),
    offline: t('printers.offline'),
    on_hold: t('service.on_hold'),
  }
  const { printer, next_job: job, clear_plate: plate } = row
  return <Card className="space-y-3">
    <div className="flex flex-wrap items-baseline justify-between gap-2">
      <h2 className="font-display text-lg font-semibold">{printer.name}</h2>
      <p className="text-[var(--brand-text-secondary)]">{Object.prototype.hasOwnProperty.call(states, row.state) ? states[row.state] : row.state}{row.finishes_at && <> · {time(row.finishes_at, formatLocale)}</>}</p>
    </div>
    {phone && plate.needed && <Task phone key={plate.last_print_ended_at}>{t('service.clear_the_plate_on_name', { name: printer.name })}</Task>}
    {(row.state === 'finishes_before_visit' || row.state === 'finishes_during_visit') &&
      <Task phone={phone}>{t('service.clear_the_plate_when_this_print')}</Task>}
    <PlateCleared printer={{ ...printer, nickname: null, plate_clear: plate, wait_for_plate_clear: plate.has_waiting_job }} />
    {job ? <div className="space-y-2" key={job.id}>
      {check && <Task phone={phone}>{check.reason}
        {check.required.map((item, index) => <span className="block font-medium" key={index}>
          {item.material ? materialLabel(item.material) : t('spoolTag.unknown')} · {item.color || t('spools.unknown_color')}
        </span>)}
      </Task>}
      {row.load.map((item, i) => <Task key={[item.slot, item.material, item.color, i].join('-')} phone={phone}>
        {t('service.load_value_color_in_slot_slot', { value: materialLabel(item.material), color: item.color, slot: item.slot })}
      </Task>)}
      {row.filament === 'no_change' && <p>{t('service.no_filament_change_needed')}</p>}
      <Task phone={phone}>
        <strong>{t('service.next_job_name', { name: job.name })}</strong>{job.duration_hours != null && <> · {formatHours(job.duration_hours, t)}</>}
        <span className="block text-[var(--brand-text-secondary)]">{job.reason}</span>
        {job.ends_at && <span className="block">{t('service.estimated_finish_time', { time: time(job.ends_at, formatLocale) })}
          {job.ends_before_following_visit === true && t('service.before_the_following_visit')}
          {job.ends_before_following_visit === false && t('service.at_or_after_the_following_visit')}
        </span>}
      </Task>
      {!phone && row.state === 'ready_now' && canDo('jobs.start') &&
        <StartNextPanel printerId={printer.id} visitJobId={job.id} />}
    </div> : <p>{row.reason}</p>}
  </Card>
}

export default function Visit() {
  const { t, formatLocale } = useTranslation()
  const names = (list: string[]) => t.locale === 'en' ? list.join(', ') : new Intl.ListFormat(t.locale).format(list)
  const phone = useMediaQuery('(pointer: coarse)') && Math.min(window.screen.width, window.screen.height) < 600
  const { data, isError, isFetching, refetch } = useQuery({
    queryKey: ['next-visit'], queryFn: nextVisit, refetchInterval: 60000,
  })
  const visit = data?.visit
  const checks = new Map(data?.unknown.map(item => [item.printer.id, item]))
  return <div className="mx-auto max-w-4xl space-y-4 p-4 text-sm [overflow-wrap:anywhere] md:p-6">
    <PageHeader icon={CalendarClock} title={visit?.active ? t('service.current_visit') : t('service.next_visit')}
      subtitle={visit ? [time(visit.start, formatLocale), visit.end && time(visit.end, formatLocale)].filter(Boolean).join(' – ') : undefined}>
      <Button variant="secondary" icon={RefreshCw} disabled={isFetching} onClick={() => void refetch()}>{t('common.refresh')}</Button>
    </PageHeader>
    {phone && <p className="text-[var(--brand-text-secondary)]">{t('service.start_and_manage_prints_on_an')}</p>}
    {isError ? <p role="alert">{t('service.could_not_load_the_visit_list')}</p>
      : !data ? <p role="status">{t('service.loading_visit_list')}</p>
      : !visit ? <Card>{data.reason} {phone
        ? t('service.on_an_ipad_or_computer_go')
        : <Link className="phone-link underline" to="/settings?tab=general#settings-attended-hours">{t('service.open_attended_hours')}</Link>}</Card>
      : <div key={visit.start} className="space-y-4">
        <Card className="space-y-2">
          <h2 className="font-display text-lg font-semibold">{t('service.bring')}</h2>
          {phone && <p>{t('service.check_marks_are_only_for_this')}</p>}
          {!data.bring.length && <p>{t('service.no_confirmed_filament_changes')}</p>}
          {data.bring.map(item => <Task key={[item.material, item.color, item.slots, ...item.printers].join('-')} phone={phone}>
            <strong>{materialLabel(item.material)} {item.color}</strong> · {t('service.count_slots', { count: item.slots })}
            {item.stock_g !== undefined && (item.stock_g === null ? t('service.stock_unknown') : t('service.value_g_on_hand', { value: item.stock_g.toLocaleString(formatLocale) }))}
            <span className="block text-[var(--brand-text-secondary)]">{names(item.printers)}</span>
          </Task>)}
          {!!data.unknown.length && <p>{t('service.check_filament_at_value', { value: names(data.unknown.map(item => item.printer.name)) })}</p>}
        </Card>
        {data.following_visit_start && <p>{t('service.following_visit_time', { time: time(data.following_visit_start, formatLocale) })}</p>}
        {!data.printers.length && <p>{t('service.no_printers_to_show')}</p>}
        {data.printers.map(row => <PrinterCard key={row.printer.id} row={row} check={checks.get(row.printer.id)} phone={phone} />)}
      </div>}
  </div>
}
