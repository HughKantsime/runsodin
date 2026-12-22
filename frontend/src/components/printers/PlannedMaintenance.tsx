import { useState } from 'react'
import { createPortal } from 'react-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useLicense } from '../../LicenseContext'
import { timeline } from '../../api'
import { useTranslation } from '../../contexts/I18nContext'
import { useFarmConfig } from '../../hooks/useFarmConfig'
import { useMediaQuery } from '../../hooks/useMediaQuery'
import { requestMessage } from '../../i18n/requestError'
import { getCurrentUser } from '../../permissions'
import { isMaintenance, ReservationDrawer, reservationTimes } from '../jobs/ReservationLane'
import { Button } from '../ui'

type Printer = { id: number; name: string; nickname?: string | null }

export default function PlannedMaintenance({ printer }: { printer: Printer }) {
  const licensed = useLicense().hasFeature('maintenance')
  const phone = useMediaQuery('(max-width: 639px)')
  const actor = getCurrentUser()
  if (!licensed || phone || actor?.role !== 'admin') return null
  return <MaintenanceControls key={printer.id} printer={printer} />
}

function MaintenanceControls({ printer }: { printer: Printer }) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const [at, setAt] = useState<number | null>(null)
  const farm = useFarmConfig(true)
  const zone = farm.data?.farm_timezone_effective?.zone
  const reservations = useQuery({
    queryKey: ['timeline', 'maintenance'],
    queryFn: () => {
      const now = Date.now()
      return timeline.reservations(new Date(now), new Date(now + 14 * 86400000))
    },
    refetchInterval: 30000,
  })
  const planned = reservations.data?.filter(row => row.printer_id === printer.id && isMaintenance(row)) ?? []
  const cancel = useMutation({
    mutationFn: (id: number) => timeline.cancelReservation(id),
    onSuccess: () => Promise.all(['timeline', 'jobs'].map(key => client.invalidateQueries({ queryKey: [key] }))),
  })
  return <div className="my-2 min-w-0 space-y-2 text-sm">
    <Button type="button" disabled={!zone || reservations.isPending} onClick={() => setAt(Date.now())}>{t('maintenance.plan')}</Button>
    {!zone && !farm.isPending && <p role="alert">{t('jobTime.load_failed')} <Button onClick={() => farm.refetch()}>{t('common.retry')}</Button></p>}
    {reservations.isError && <p role="alert">{requestMessage(reservations.error, t)} <Button onClick={() => reservations.refetch()}>{t('common.retry')}</Button></p>}
    {zone && planned.length > 0 && <ul className="space-y-1">
      {planned.map(row => <li key={row.id}>
        {t('maintenance.title')} · {reservationTimes(row, zone)}{row.note ? ` · ${row.note}` : ''}{' '}
        {row.can_cancel && <Button type="button" size="sm" variant="ghost" disabled={cancel.isPending}
          onClick={() => cancel.mutate(row.id)}>{t('common.cancel')}</Button>}
      </li>)}
    </ul>}
    {cancel.isError && <p role="alert">{requestMessage(cancel.error, t)}</p>}
    {at !== null && zone && createPortal(<ReservationDrawer selection={{ at }} printer={printer}
      zone={zone} maintenanceOnly close={() => setAt(null)} />, document.body)}
  </div>
}
