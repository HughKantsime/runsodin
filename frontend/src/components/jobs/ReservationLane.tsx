import { useTranslation } from '../../contexts/I18nContext'
import { useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { orgs, timeline, users } from '../../api'
import { getCurrentUser } from '../../permissions'
import type { PrinterReservation, TimelineResponse } from '../../types'
import { farmWallMinute, farmWindow } from '../../utils/farmTime'
import DetailDrawer from '../shared/DetailDrawer'

type Props = {
  data: TimelineResponse
  printer: { id: number; name: string; nickname?: string | null }
  start: number
  end: number
  list?: boolean
}

type Selection = { at: number } | { booking: PrinterReservation }

export function isMaintenance(row: PrinterReservation) {
  return row.reserved_for_user_id === null && row.org_id === null
}

// Use the painted widths so zoom, font changes and the sticky printer column
// all participate in the same fit check as the reservation buttons.
function ReserveLabel({ rows, start, end, text }: { rows: PrinterReservation[]; start: number; end: number; text: string }) {
  const ref = useRef<HTMLSpanElement>(null)
  const [fit, setFit] = useState<{ left: number; spare: number } | null>(null)
  useLayoutEffect(() => {
    const label = ref.current!
    const button = label.parentElement!
    const lane = button.parentElement!
    const scroller = lane.closest('.overflow-auto, .f-schedule-scroll')
    const printerCell = lane.closest('.timeline-grid, .f-lane-track')?.previousElementSibling
    const bookings = [...lane.querySelectorAll('button')].filter(el => el !== button)
    function measure() {
      const bounds = button.getBoundingClientRect()
      const style = getComputedStyle(label)
      const wordWidth = label.getBoundingClientRect().width
        - (parseFloat(style.paddingLeft) || 0) - (parseFloat(style.paddingRight) || 0)
      const limit = scroller
        ? Math.min(bounds.right, scroller.getBoundingClientRect().left + scroller.clientLeft + scroller.clientWidth)
        : bounds.right
      let x = Math.max(bounds.left, printerCell?.getBoundingClientRect().right ?? bounds.left)
      let gapEnd = limit
      const occupied = bookings.map(el => el.getBoundingClientRect()).sort((a, b) => a.left - b.left)
      for (const box of occupied) {
        if (x + wordWidth <= box.left) {
          gapEnd = Math.min(box.left, limit)
          break
        }
        x = Math.max(x, box.right)
      }
      const spare = gapEnd - x - wordWidth
      setFit(wordWidth > 0 && spare >= 0 ? { left: x - bounds.left, spare } : null)
    }
    measure()
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure)
    for (const el of [label, button, scroller, printerCell, ...bookings]) if (el) observer?.observe(el)
    scroller?.addEventListener('scroll', measure, { passive: true })
    return () => { observer?.disconnect(); scroller?.removeEventListener('scroll', measure) }
  }, [rows, start, end, text])
  return <span ref={ref} aria-hidden="true"
    className="absolute top-1/2 -translate-y-1/2 z-30 w-max whitespace-nowrap bg-[var(--brand-card-bg)]"
    style={{ left: fit?.left ?? 0, visibility: fit ? 'visible' : 'hidden',
      paddingInline: fit ? `min(0.25rem, ${Math.floor(fit.spare / 2)}px)` : 0 }}>{text}</span>
}

export default function ReservationLane({ data, printer, start, end, list }: Props) {
  const { t } = useTranslation()
  const [selection, setSelection] = useState<Selection | null>(null)
  const actor = getCurrentUser()
  const zone = data.farm_timezone
  if (!data.reservations_enabled || !zone) return null
  const rows = (data.reservations || []).filter(r => r.printer_id === printer.id)
  const maintenanceOnly = data.reservations_mode === 'maintenance'
  const canReserve = actor?.id && (actor.role === 'admin' || (!maintenanceOnly && actor.role === 'operator'))
  const name = printer.nickname || printer.name
  const action = maintenanceOnly ? t('maintenance.plan') : t('planner.reserve')
  const reserve = canReserve ? <button type="button" aria-label={maintenanceOnly ? t('maintenance.plan_on', { name }) : t('planner.reserve_name', { name })}
    className={list ? 'underline' : 'reserve-space absolute inset-0 w-full text-left hover:bg-[var(--brand-input-bg)]'}
    onClick={event => {
      event.stopPropagation()
      const box = event.currentTarget.getBoundingClientRect()
      const at = list || !event.detail || !box.width ? Math.max(start, Date.now())
        : start + Math.max(0, Math.min(1, (event.clientX - box.left) / box.width)) * (end - start)
      setSelection({ at: Math.floor(Math.min(at, end - 900000) / 900000) * 900000 })
    }}>
    {list ? action : <ReserveLabel rows={rows} start={start} end={end} text={action} />}
  </button> : null

  return <>
    <div className={list ? 'space-y-1 p-2' : 'reservation-lane absolute inset-x-0 bottom-0 h-5 overflow-hidden text-xs'}
      aria-label={t('planner.reservations', { name })}>
      {list && (canReserve || rows.length > 0) && <strong className="mr-2">{name}</strong>}
      {reserve}
      {rows.map(r => {
        const left = Math.max(start, Date.parse(r.starts_at)), right = Math.min(end, Date.parse(r.ends_at))
        if (right <= left) return null
        const times = reservationTimes(r, zone)
        const label = `${isMaintenance(r) ? t('maintenance.title') : r.holder}${r.note ? ' · ' + r.note : ''}`
        return <button type="button" key={r.id} title={`${label} · ${times}`} aria-label={`${label} · ${times}`}
          className={list ? 'block underline' : 'reservation-booking absolute inset-y-0 z-10 truncate border-x px-1 text-left bg-[var(--brand-card-bg)]'}
          style={list ? undefined : { left: `${100 * (left - start) / (end - start)}%`, width: `${100 * (right - left) / (end - start)}%`,
            backgroundImage: 'repeating-linear-gradient(135deg, transparent 0 4px, var(--brand-card-border) 4px 6px)' }}
          onClick={e => { e.stopPropagation(); setSelection({ booking: r }) }}>{label}{list && ` · ${times}`}</button>
      })}
    </div>
    {selection && ('booking' in selection || canReserve) && createPortal(<ReservationDrawer selection={selection} printer={printer} zone={zone} maintenanceOnly={maintenanceOnly}
      close={() => setSelection(null)} />, document.body)}
  </>
}

export function reservationTimes(row: PrinterReservation, zone: string) {
  const fmt = new Intl.DateTimeFormat(undefined, { timeZone: zone, dateStyle: 'short', timeStyle: 'short' })
  return `${fmt.format(new Date(row.starts_at))} – ${fmt.format(new Date(row.ends_at))} (${zone})`
}

export function ReservationDrawer({ selection, printer, zone, close, maintenanceOnly }: {
  selection: Selection; printer: Props['printer']; zone: string; close: () => void; maintenanceOnly: boolean
}) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const actor = getCurrentUser()
  const booking = 'booking' in selection ? selection.booking : null
  const at = 'at' in selection ? selection.at : Date.now()
  const [start, setStart] = useState(() => farmWallMinute(new Date(at), zone))
  const [end, setEnd] = useState(() => farmWallMinute(new Date(at + 3600000), zone))
  const [holder, setHolder] = useState(`user:${actor?.id}`)
  const [note, setNote] = useState('')
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  const admin = actor?.role === 'admin' && !booking && !maintenanceOnly
  const people = useQuery({ queryKey: ['users', 'reservation', actor?.group_id], queryFn: () => users.list(), enabled: admin })
  const groups = useQuery({ queryKey: ['orgs', 'reservation'], queryFn: () => orgs.list(), enabled: admin && !actor?.group_id })
  async function save() {
    if (saving) return
    setSaving(true)
    setError('')
    try {
      if (booking) await timeline.cancelReservation(booking.id)
      else {
        const window = farmWindow(start, end, zone, t)
        if (Date.parse(window.end) - Date.parse(window.start) > 14 * 86400000) throw new Error(t('planner.choose_a_reservation_of_14'))
        const [type, id] = maintenanceOnly ? ['block'] : holder.split(':')
        await timeline.reserve(printer.id, { starts_at: window.start, ends_at: window.end, note,
          ...(type === 'user' && { reserved_for_user_id: Number(id) }), ...(type === 'org' && { org_id: Number(id) }) })
      }
      await Promise.all(['timeline', 'jobs'].map(key => queryClient.invalidateQueries({ queryKey: [key] })))
      close()
    } catch (e) {
      setError(e instanceof Error ? e.message : t('planner.could_not_save_this_reservation'))
    } finally { setSaving(false) }
  }
  const name = printer.nickname || printer.name
  const title = booking ? t('planner.reservation_on', { value: name })
    : maintenanceOnly ? t('maintenance.plan_on', { name }) : t('planner.reserve_name', { name })
  return <DetailDrawer open onClose={close} title={title}>
    {booking ? <div className="space-y-3">
      <p>{isMaintenance(booking) ? t('maintenance.title') : booking.holder}</p><p>{reservationTimes(booking, zone)}</p>{booking.note && <p>{booking.note}</p>}
      {booking.can_cancel && (!maintenanceOnly || actor?.role === 'admin') && <button type="button" disabled={saving} onClick={save}>{t('planner.cancel_reservation')}</button>}
    </div> : <form className="grid gap-4" onSubmit={e => { e.preventDefault(); void save() }}>
      <p>{t('planner.farm_time', { zone })}</p>
      <label>{t('jobTime.start')}<input className="block" type="datetime-local" required value={start} onChange={e => setStart(e.target.value)} /></label>
      <label>{t('jobTime.end')}<input className="block" type="datetime-local" required value={end} onChange={e => setEnd(e.target.value)} /></label>
      {!maintenanceOnly && <label>{t('planner.reserve_for')}<select className="block" value={holder} onChange={e => setHolder(e.target.value)}>
        <option value={`user:${actor?.id}`}>{t('planner.me')}</option>
        {actor?.group_id && <option value={`org:${actor.group_id}`}>{t('planner.my_organisation')}</option>}
        {admin && <option value="block">{t('planner.block_all_jobs')}</option>}
        {admin && people.data?.filter(u => u.id !== actor?.id && u.is_active && (!actor?.group_id || u.group_id === actor.group_id)).map(u =>
          <option key={u.id} value={`user:${u.id}`}>{u.username}</option>)}
        {admin && !actor?.group_id && groups.data?.map(g => <option key={g.id} value={`org:${g.id}`}>{g.name}</option>)}
      </select></label>}
      {admin && (people.isError || groups.isError) && <p role="alert">{t('planner.some_reservation_holders_could_not')}</p>}
      <label>{t('planner.note')}<input className="block w-full" maxLength={120} value={note} onChange={e => setNote(e.target.value)} /></label>
      <button type="submit" disabled={saving}>{maintenanceOnly ? t('maintenance.plan') : t('planner.reserve')}</button>
    </form>}
    {error && <p role="alert">{error}</p>}
  </DetailDrawer>
}
