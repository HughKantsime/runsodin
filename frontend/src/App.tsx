import { useTranslation } from './contexts/I18nContext'
import { CurrencyProvider } from './contexts/DisplayCurrency'
import { FleetSummary } from './components/foundry/FleetSummary'
// Self-hosted fonts (GDPR — no Google Fonts CDN)
// Default theme fonts — always loaded
import '@fontsource/ibm-plex-mono/400.css'
import '@fontsource/ibm-plex-mono/400-italic.css'
import '@fontsource/ibm-plex-mono/500.css'
import '@fontsource/ibm-plex-mono/600.css'
import '@fontsource/ibm-plex-mono/700.css'
import '@fontsource/ibm-plex-sans/300.css'
import '@fontsource/ibm-plex-sans/400.css'
import '@fontsource/ibm-plex-sans/500.css'
import '@fontsource/ibm-plex-sans/600.css'
import '@fontsource/ibm-plex-sans/700.css'
// Branding-selectable fonts (Inter, JetBrains Mono, Space Grotesk) are
// lazy-loaded by BrandingContext when selected — see loadBrandingFonts()

import { useState, useEffect } from 'react'
import * as Page from './routePages'
import { Routes, Route, Navigate, useLocation, createRoutesFromElements, matchRoutes, renderMatches } from 'react-router-dom'
import { useCloseOnNavigate } from './hooks/useCloseOnNavigate'
import Toast from './components/ui/Toast'
import FoundryPage from './components/foundry/Page'
import ProGate from './components/shared/ProGate'
import AlertBell from './components/notifications/AlertBell'
import { PrintControlsProvider } from './components/printers/PrintControls'
import EmergencyStop from './components/printers/EmergencyStop'
import UpgradeBanner from './components/shared/UpgradeBanner'
import LiveUpdatesNotice from './components/shared/LiveUpdatesNotice'
import GlobalSearch from './components/shared/GlobalSearch'
import MfaSignInNotice from './components/auth/MfaSignInNotice'
import Login from './pages/auth/Login'
import Setup from './pages/auth/Setup'
import ResetPassword from './pages/auth/ResetPassword'
import { setup } from './api'
import useWebSocket from './hooks/useWebSocket'
import useKeyboardShortcuts from './hooks/useKeyboardShortcuts'
import KeyboardShortcutsModal from './components/shared/KeyboardShortcutsModal'
import Sidebar from './components/layout/Sidebar'
import MobileHeader from './components/layout/MobileHeader'
import MobileBottomNav from './components/ui/MobileBottomNav'
import ThemeToggle from './components/layout/ThemeToggle'
import ProtectedRoute from './components/auth/ProtectedRoute'
import CameraPipProvider from './components/printers/CameraPipProvider'
import RoleGate from './components/auth/RoleGate'
import NotFound from './components/layout/NotFound'


// These pages use the pre-sign-in locale and can show global branding immediately.
// TV still requires a verified session before displaying any dashboard data.
const standaloneRoutes = createRoutesFromElements(<>
  <Route path="/setup" element={<FoundryPage name="/setup"><Setup /></FoundryPage>} />
  <Route path="/login" element={<FoundryPage name="/login"><Login /></FoundryPage>} />
  <Route path="/reset-password" element={<FoundryPage name="/reset-password"><ResetPassword /></FoundryPage>} />
  <Route path="/overlay/:printerId" element={<FoundryPage name="/overlay/:printerId"><Page.Overlay /></FoundryPage>} />
  <Route path="/tv" element={<FoundryPage name="/tv"><ProtectedRoute><Page.TVDashboard /></ProtectedRoute></FoundryPage>} />
</>)

export function matchStandalonePage(pathname: string) {
  return matchRoutes(standaloneRoutes, pathname)
}

export default function App() {
  const { t } = useTranslation()

  const { paused } = useWebSocket() ?? { paused: false }
  const { showHelp, setShowHelp } = useKeyboardShortcuts()

  const standalone = matchStandalonePage(useLocation().pathname)
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false)

  // Close the drawer on any navigation (back, search result, programmatic), not only on a menu click
  useCloseOnNavigate(() => setMobileMenuOpen(false))

  // Check if first-time setup is needed
  useEffect(() => {
    const path = standalone?.[0].route.path
    if (path === '/setup' || path === '/tv') return
    setup.status()
      .then(data => {
        if (data.needs_setup) {
          window.location.href = '/setup'
        }
      })
      .catch(() => {})
  }, [])

  if (standalone) return <Page.Boundary>{renderMatches(standalone)}</Page.Boundary>

  return (
    <ProtectedRoute>
      <CurrencyProvider>
      <PrintControlsProvider>
      <CameraPipProvider>
      <div className="h-screen flex flex-col md:flex-row overflow-hidden" onMouseOver={Page.warmLink} onFocus={Page.warmLink}>
        {/* Skip to content — WCAG 2.4.1 */}
        <a href="#main-content" className="sr-only focus:not-sr-only focus:absolute focus:z-[100] focus:top-2 focus:left-2 focus:px-4 focus:py-2 focus:bg-[var(--brand-primary)] focus:text-[var(--brand-on-primary)] focus:rounded-lg focus:text-sm">
          {t('frame.skip')}
        </a>

        {/* Mobile header with hamburger */}
        <MobileHeader onMenuClick={() => setMobileMenuOpen(true)} />

        {/* Sidebar - hidden on mobile until opened */}
        <Sidebar
          mobileOpen={mobileMenuOpen}
          onMobileClose={() => setMobileMenuOpen(false)}
        />

        {/* Main content */}
        <div className="flex-1 flex flex-col overflow-hidden mb-[calc(3.5rem+env(safe-area-inset-bottom))] md:mb-0">
          {/* Desktop search header */}
          <div className="hidden md:flex items-center justify-end gap-3 px-4 py-2 border-b border-[var(--brand-card-border)]" role="toolbar" aria-label={t('frame.actions')} style={{ backgroundColor: 'var(--brand-content-bg)' }}>
            <FleetSummary />
            <GlobalSearch />
            <ThemeToggle />
            <AlertBell />
          </div>
          <UpgradeBanner />
          <LiveUpdatesNotice paused={paused} />
          <main id="main-content" tabIndex={-1} className="flex-1 overflow-auto" style={{ backgroundColor: 'var(--brand-content-bg)' }}>
          {/* Screen reader live region for async status announcements */}
          <div role="status" aria-live="polite" aria-atomic="true" className="sr-only" id="sr-status" />
          <Page.Boundary warmMenu>
          <Routes>
            <Route path="/" element={<FoundryPage name="/"><MfaSignInNotice /><RoleGate page="dashboard"><Page.Dashboard /></RoleGate></FoundryPage>} />
            <Route path="/timeline" element={<FoundryPage name="/timeline"><RoleGate page="timeline"><Page.Timeline /></RoleGate></FoundryPage>} />
            <Route path="/serials/:serial" element={<FoundryPage name="/serials/:serial"><Page.SerialLookup /></FoundryPage>} />
            <Route path="/jobs" element={<FoundryPage name="/jobs"><RoleGate page="jobs"><Page.Jobs /></RoleGate></FoundryPage>} />
            <Route path="/visit" element={<FoundryPage name="/visit"><RoleGate page="printers"><ProGate feature="visit_list"><Page.Visit /></ProGate></RoleGate></FoundryPage>} />
            <Route path="/printers" element={<FoundryPage name="/printers"><RoleGate page="printers"><Page.Printers /></RoleGate></FoundryPage>} />
            <Route path="/printers/:id" element={<FoundryPage name="/printers/:id"><RoleGate page="printers"><Page.PrinterDetail /></RoleGate></FoundryPage>} />
            <Route path="/models" element={<FoundryPage name="/models"><RoleGate page="models"><Page.Models /></RoleGate></FoundryPage>} />
            <Route path="/plate-plans" element={<FoundryPage name="/plate-plans"><RoleGate page="models"><ProGate feature="plate_planner"><Page.PlatePlans /></ProGate></RoleGate></FoundryPage>} />
            <Route path="/plate-plans/:id" element={<FoundryPage name="/plate-plans/:id"><RoleGate page="models"><ProGate feature="plate_planner"><Page.PlatePlans /></ProGate></RoleGate></FoundryPage>} />
            <Route path="/profiles" element={<FoundryPage name="/profiles"><Page.Profiles /></FoundryPage>} />
            <Route path="/calculator" element={<FoundryPage name="/calculator"><RoleGate page="calculator"><Page.CalculatorPage /></RoleGate></FoundryPage>} />
            <Route path="/analytics" element={<FoundryPage name="/analytics"><RoleGate page="analytics"><ProGate feature="analytics"><Page.Analytics /></ProGate></RoleGate></FoundryPage>} />
            <Route path="/utilization" element={<FoundryPage name="/utilization"><RoleGate page="analytics"><ProGate feature="analytics"><Page.Utilization /></ProGate></RoleGate></FoundryPage>} />
            <Route path="/upload" element={<FoundryPage name="/upload"><RoleGate page="upload"><Page.Upload /></RoleGate></FoundryPage>} />
            <Route path="/spools" element={<FoundryPage name="/spools"><RoleGate page="spools"><Page.Spools /></RoleGate></FoundryPage>} />
            <Route path="/consumables" element={<FoundryPage name="/consumables"><RoleGate page="products"><ProGate feature="products"><Page.Consumables /></ProGate></RoleGate></FoundryPage>} />
            <Route path="/account" element={<FoundryPage name="/account"><Page.Account /></FoundryPage>} />
            <Route path="/settings" element={<FoundryPage name="/settings"><RoleGate page="settings"><Page.SettingsPage /></RoleGate></FoundryPage>} />
            <Route path="/admin" element={<FoundryPage name="/admin"><RoleGate page="admin"><Navigate to="/settings" replace /></RoleGate></FoundryPage>} />
            <Route path="/permissions" element={<FoundryPage name="/permissions"><RoleGate page="admin"><ProGate feature="permissions"><Navigate to="/settings" replace /></ProGate></RoleGate></FoundryPage>} />
            <Route path="/maintenance" element={<FoundryPage name="/maintenance"><RoleGate page="maintenance"><ProGate feature="maintenance"><Page.Maintenance /></ProGate></RoleGate></FoundryPage>} />
            <Route path="/cameras" element={<FoundryPage name="/cameras"><RoleGate page="cameras"><Page.Cameras /></RoleGate></FoundryPage>} />
            <Route path="/cameras/:id" element={<FoundryPage name="/cameras/:id"><RoleGate page="cameras"><Page.CameraDetail /></RoleGate></FoundryPage>} />
            <Route path="/branding" element={<FoundryPage name="/branding"><RoleGate page="branding"><ProGate feature="branding"><Navigate to="/settings" replace /></ProGate></RoleGate></FoundryPage>} />
            <Route path="/products" element={<FoundryPage name="/products"><RoleGate page="products"><ProGate feature="products"><Page.Products /></ProGate></RoleGate></FoundryPage>} />
            <Route path="/orders" element={<FoundryPage name="/orders"><RoleGate page="orders"><ProGate feature="orders"><Page.Orders /></ProGate></RoleGate></FoundryPage>} />
            <Route path="/alerts" element={<FoundryPage name="/alerts"><RoleGate page="alerts"><Page.Alerts /></RoleGate></FoundryPage>} />
            <Route path="/detections" element={<FoundryPage name="/detections"><Page.Detections /></FoundryPage>} />
            <Route path="/education-reports" element={<FoundryPage name="/education-reports"><RoleGate page="education_reports"><ProGate feature="usage_reports" tier="Pro"><Page.EducationReports /></ProGate></RoleGate></FoundryPage>} />
            <Route path="/education" element={<FoundryPage name="/education"><RoleGate page="education"><ProGate feature="education_workflows" tier="Education"><Page.EducationWorkbench /></ProGate></RoleGate></FoundryPage>} />
            <Route path="/timelapses" element={<FoundryPage name="/timelapses"><Page.Timelapses /></FoundryPage>} />
            <Route path="/archives/settle" element={<FoundryPage name="/archives/settle"><Page.SettleQueue /></FoundryPage>} />
            <Route path="/archives" element={<FoundryPage name="/archives"><Page.ArchivesPage /></FoundryPage>} />
            <Route path="/projects" element={<FoundryPage name="/projects"><Page.ProjectsPage /></FoundryPage>} />
            <Route path="/print-log" element={<FoundryPage name="/print-log"><Page.PrintLog /></FoundryPage>} />
            <Route path="/audit" element={<FoundryPage name="/audit"><RoleGate page="audit"><Page.AuditLogs /></RoleGate></FoundryPage>} />
            <Route path="*" element={<FoundryPage name="*"><NotFound /></FoundryPage>} />
          </Routes>
          </Page.Boundary>
          <Toast />
      {showHelp && <KeyboardShortcutsModal onClose={() => setShowHelp(false)} />}
            <EmergencyStop />
            <div className="text-center py-4 text-[10px] text-[var(--brand-text-muted)] select-none">{t('login.powered')}</div>
            {/* Spacer for mobile bottom nav */}
            <div className="h-14 md:hidden" />
          </main>
        </div>
        <MobileBottomNav />
      </div>
      </CameraPipProvider>
      </PrintControlsProvider>
      </CurrencyProvider>
    </ProtectedRoute>
  )
}
