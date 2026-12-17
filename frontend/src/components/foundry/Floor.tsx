import { useTranslation } from '../../contexts/I18nContext'
import { useEffect } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { canAccessPage } from '../../permissions'
import useCameraList from '../../hooks/useCameraList'
import SystemNoticesBanner from '../admin/SystemNoticesBanner'
import GettingStartedChecklist from '../shared/GettingStartedChecklist'
import PrintNextCard from '../orders/PrintNextCard'
import { useFoundry } from '../../hooks/themePreferences'
import DensityToggle from './DensityToggle'
import { Fleet } from './PrinterRows'
import UnaccountedFilament from './UnaccountedFilament'
import NeedsYouBanner from './NeedsYouBanner'
import DoneBeforeWindowCard from './DoneBeforeWindowCard'
import CameraView from './CameraView'
import { Schedule } from './ScheduleLane'
import { useFloorData, useFleet, useNow } from './data'
import { fleetCounts } from '../../utils/fleetCounts'

export function FleetSummary() {
  return useFoundry() ? <Summary /> : null
}
function Summary() {
  const { t } = useTranslation()
  const fleet = useFleet()
  useNow()
  if (!fleet.data || fleet.isError) return null
  const { printing, ready, attention } = fleetCounts(fleet.data.filter(p => p.is_active))
  return <div className="f-fleet-summary f-mono"><span>{t('floor.counts', { count: printing, printing, ready: t('floor.ready', { count: ready }) })}</span>{attention > 0 && canAccessPage('dashboard') && <Link to="/#needs-you">{t('floor.attention', { count: attention })}</Link>}</div>
}
export default function Floor() {
  const { t } = useTranslation()
  const { fleet, prints, queue, notices } = useFloorData()
  const cameras = useCameraList()
  const now = useNow()
  const location = useLocation()
  useEffect(() => { if (location.hash) document.getElementById(location.hash.slice(1))?.scrollIntoView() }, [location.hash, fleet.data])
  const printers = (fleet.data || []).filter(p => p.is_active)
  return <div className="f-page">
    <SystemNoticesBanner />
    <header className="f-row"><div><h1>{t('floor.title')}</h1><p className="f-secondary">{t('floor.subtitle')}</p></div><div className="f-actions"><DensityToggle />{canAccessPage('jobs') && <Link className="f-primary" to="/jobs">{t('floor.schedule')}</Link>}</div></header>
    <DoneBeforeWindowCard printers={printers} prints={prints.data} now={now} />
    <GettingStartedChecklist />
    <PrintNextCard />
    {fleet.isError ? <p role="alert">{t('floor.load_error')} <button onClick={() => fleet.refetch()}>{t('common.retry')}</button></p> : fleet.isLoading ? <p role="status">{t('floor.loading')}</p> : <>
      <NeedsYouBanner printers={printers} prints={prints.data} alerts={notices.data} cameraIds={cameras.isError ? [] : (cameras.data || []).map(c => c.id)} now={now} />
      <UnaccountedFilament />
      {(prints.isError || queue.isError || notices.isError) && <p role="status">{t('floor.partial')}</p>}
      <Fleet printers={printers} alerts={canAccessPage('alerts') ? notices.data : undefined} prints={prints.data} queue={queue.data} now={now} />
      {!printers.length && <p>{t('floor.empty')}</p>}
      <div className="f-floor-lower">{canAccessPage('cameras') && <section><h2>{t('cameras.title')}</h2>{cameras.isError ? <p role="alert">{t('floor.camera_error')} <button onClick={() => cameras.refetch()}>{t('common.retry')}</button></p> : <CameraView cameras={cameras.data || []} printers={printers} prints={prints.data} />}</section>}
        {canAccessPage('timeline') && <Schedule printers={printers} prints={prints.data} queue={queue.data} now={now} />}
      </div>
    </>}
  </div>
}
