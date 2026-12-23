import React from 'react'
import ReactDOM from 'react-dom/client'
import { onlineManager, QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { BrowserRouter } from 'react-router-dom'
import { sharePrinterData } from './utils/printerLiveValues'
import { DisplayEntry } from './pages/dashboard/DisplayScreen'
import SessionApp from './SessionApp'
import OIDCBootstrap from './components/auth/OIDCBootstrap'
import ErrorBoundary from './components/shared/ErrorBoundary'
import { LicenseProvider } from './LicenseContext'
import { loadLocale, localeLoaded, savedLocale, type Locale } from './i18n/translate'
import './index.css'
import '@fontsource/inter/400.css'
import '@fontsource/inter/500.css'
import '@fontsource/inter/600.css'
import '@fontsource/inter/700.css'
import './fjord-tokens.css'
import './fjord.css'

// A cached shell can start offline, before the first connectivity event.
if (!navigator.onLine) onlineManager.setOnline(false)

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 1000 * 30, // 30 seconds
      refetchInterval: 1000 * 60, // 1 minute
    },
  },
})

queryClient.setQueryDefaults(['printers'], { structuralSharing: sharePrinterData })
queryClient.setQueryDefaults(['printer'], { structuralSharing: sharePrinterData })

// Register service worker for PWA install + push notifications
if ('serviceWorker' in navigator) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/sw.js').catch(() => {})
  })
}

function renderApp(pendingLocale?: Promise<Locale>) {
  ReactDOM.createRoot(document.getElementById('root')).render(
    <React.StrictMode>
      <ErrorBoundary>
        <OIDCBootstrap pendingLocale={pendingLocale}>
          <QueryClientProvider client={queryClient}>
            <BrowserRouter>
              <DisplayEntry pendingLocale={pendingLocale}>
                <LicenseProvider>
                  <SessionApp pendingLocale={pendingLocale} />
                </LicenseProvider>
              </DisplayEntry>
            </BrowserRouter>
          </QueryClientProvider>
        </OIDCBootstrap>
      </ErrorBoundary>
    </React.StrictMode>,
  )
}

const saved = savedLocale()
if (localeLoaded(saved)) {
  renderApp()
} else {
  const loading = loadLocale(saved).then(() => saved)
  let timedOut = false
  const timer = setTimeout(() => {
    timedOut = true
    renderApp(loading)
  }, 3000)
  const start = () => {
    clearTimeout(timer)
    if (!timedOut) renderApp()
  }
  loading.then(start, start)
}
