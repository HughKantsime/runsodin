import { lazy, Suspense, useEffect, useState, type ComponentProps, type ComponentType, type ReactNode, type SyntheticEvent } from 'react'
import { useIsFetching } from '@tanstack/react-query'
import { useLocation } from 'react-router-dom'
import ErrorBoundary from './components/shared/ErrorBoundary'
import Button from './components/ui/Button'
import { useTranslation } from './contexts/I18nContext'
import { clearPageReload, PageLoadError } from './pageRecovery'

const navigation = new Map<string, () => Promise<unknown>>()

function page<T extends ComponentType<any>>(path: string, load: () => Promise<{ default: T }>) {
  let request: ReturnType<typeof load> | undefined
  const fetchPage = () => request ??= load().catch(() => {
    request = undefined
    throw new PageLoadError()
  })
  navigation.set(path, fetchPage)
  // Vite rethrows the payload of vite:preloadError into import(). Leave the
  // event uncancelled so only a mounted route can trigger recovery.
  const Page = lazy(fetchPage)
  return function RoutePage(props: ComponentProps<typeof Page>) {
    // Suspense commits this effect only when the page is shown, never on prefetch.
    useEffect(clearPageReload, [])
    return <Page {...props} />
  }
}

export const Dashboard = page('/', () => import('./pages/dashboard/Dashboard'))
export const EducationWorkbench = page('/education', () => import('./pages/education/EducationWorkbench'))
export const Jobs = page('/jobs', () => import('./pages/jobs/Jobs'))
export const Timeline = page('/timeline', () => import('./pages/jobs/Timeline'))
export const Upload = page('/upload', () => import('./pages/jobs/Upload'))
export const Models = page('/models', () => import('./pages/models/Models'))
export const PlatePlans = page('/plate-plans', () => import('./pages/models/PlatePlans'))
export const Orders = page('/orders', () => import('./pages/orders/Orders'))
export const Printers = page('/printers', () => import('./pages/printers/Printers'))
export const Cameras = page('/cameras', () => import('./pages/printers/Cameras'))
export const Alerts = page('/alerts', () => import('./pages/notifications/Alerts'))
export const Maintenance = page('/maintenance', () => import('./pages/printers/Maintenance'))
export const Spools = page('/spools', () => import('./pages/inventory/Spools'))
export const Profiles = page('/profiles', () => import('./pages/models/Profiles'))
export const Products = page('/products', () => import('./pages/orders/Products'))
export const Consumables = page('/consumables', () => import('./pages/inventory/Consumables'))
export const ArchivesPage = page('/archives', () => import('./pages/archives/Archives'))
export const PrintLog = page('/print-log', () => import('./pages/analytics/PrintLog'))
export const Timelapses = page('/timelapses', () => import('./pages/archives/Timelapses'))
export const ProjectsPage = page('/projects', () => import('./pages/models/Projects'))
export const Detections = page('/detections', () => import('./pages/vision/Detections'))
export const Analytics = page('/analytics', () => import('./pages/analytics/Analytics'))
export const Utilization = page('/utilization', () => import('./pages/analytics/Utilization'))
export const EducationReports = page('/education-reports', () => import('./pages/analytics/EducationReports'))
export const CalculatorPage = page('/calculator', () => import('./pages/orders/Calculator'))
export const SettingsPage = page('/settings', () => import('./pages/admin/Settings'))
export const Account = page('/account', () => import('./pages/auth/Account'))

export const SerialLookup = page('/serials/:serial', () => import('./pages/jobs/SerialLookup'))
export const Visit = page('/visit', () => import('./pages/printers/Visit'))
export const PrinterDetail = page('/printers/:id', () => import('./pages/printers/PrinterDetail'))
export const CameraDetail = page('/cameras/:id', () => import('./pages/printers/CameraDetail'))
export const TVDashboard = page('/tv', () => import('./pages/dashboard/TVDashboard'))
export const AuditLogs = page('/audit', () => import('./pages/admin/AuditLogs'))
export const Overlay = page('/overlay/:printerId', () => import('./pages/dashboard/Overlay'))
export const SettleQueue = page('/archives/settle', () => import('./pages/archives/SettleQueue'))

function canPrefetch() {
  const { connection } = navigator as Navigator & { connection?: { saveData?: boolean; effectiveType?: string } }
  return !connection?.saveData && !['2g', 'slow-2g'].includes(connection?.effectiveType)
}

export function warmLink(event: SyntheticEvent) {
  const link = event.target instanceof Element && event.target.closest<HTMLAnchorElement>('a[href^="/"]')
  if (link && link.origin === location.origin && canPrefetch()) {
    void navigation.get(link.pathname)?.().catch(() => {})
  }
}

// Mount inside Suspense so a slow first page gets priority over idle work.
function WarmMenu() {
  const busy = useIsFetching() > 0
  useEffect(() => {
    if (busy || !canPrefetch()) return
    let stopped = false
    const warm = async () => {
      // Use the links this session actually has, in menu order. Desktop
      // and mobile can link to the same page.
      const links = document.querySelectorAll<HTMLAnchorElement>('nav a[href], [role="navigation"] a[href]')
      const paths = new Set(Array.from(links, link => link.pathname))
      for (const path of paths) {
        if (stopped || !canPrefetch()) return
        await navigation.get(path)?.().catch(() => {})
      }
    }
    const idle = typeof window.requestIdleCallback === 'function'
    const id = idle ? window.requestIdleCallback(warm) : window.setTimeout(warm, 1500)
    return () => {
      stopped = true
      if (idle) window.cancelIdleCallback?.(id)
      else window.clearTimeout(id)
    }
  }, [busy])
  return null
}

function Loading() {
  const { t } = useTranslation()
  const [slow, setSlow] = useState(false)
  useEffect(() => {
    const timer = window.setTimeout(() => setSlow(true), 15_000)
    return () => window.clearTimeout(timer)
  }, [])
  return <div className="min-h-[50vh] space-y-4 p-4">
    <p role="status">{t('common.loading')}</p>
    {slow && <Button onClick={() => window.location.reload()}>{t('frame.reload')}</Button>}
  </div>
}

export function Boundary({ children, warmMenu = false }: { children: ReactNode; warmMenu?: boolean }) {
  const { pathname } = useLocation()
  return <ErrorBoundary key={pathname}>
    <Suspense fallback={<Loading />}>
      {children}
      {warmMenu && <WarmMenu />}
    </Suspense>
  </ErrorBoundary>
}
