import { useTranslation } from '../../contexts/I18nContext'
import { Link } from 'react-router-dom'
import { canAccessPage } from '../../permissions'
import { useFoundry } from '../../hooks/themePreferences'
import { useFleet, useNow } from './data'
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
