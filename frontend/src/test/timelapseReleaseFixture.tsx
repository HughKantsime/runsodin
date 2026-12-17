import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { loadLocale, savedLocale } from '../i18n/translate'
import { I18nProvider } from '../contexts/I18nContext'
import { MemoryRouter } from 'react-router-dom'
import TimelapseArchive from '../components/admin/TimelapseArchive'
import Timelapses from '../pages/archives/Timelapses'
import { refreshPermissions, getCurrentUser } from '../permissions'

async function mount() {
  await loadLocale(savedLocale())
  await refreshPermissions()
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  client.setQueryData(['auth', 'me'], getCurrentUser())
  createRoot(document.getElementById('root')!).render(<QueryClientProvider client={client}>
    <MemoryRouter><I18nProvider localOnly><TimelapseArchive /><Timelapses /></I18nProvider></MemoryRouter>
  </QueryClientProvider>)
}
void mount()
