import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import TimelapseArchive from '../components/admin/TimelapseArchive'
import Timelapses from '../pages/archives/Timelapses'
import { refreshPermissions, getCurrentUser } from '../permissions'

async function mount() {
  await refreshPermissions()
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  client.setQueryData(['auth', 'me'], getCurrentUser())
  createRoot(document.getElementById('root')!).render(<QueryClientProvider client={client}>
    <MemoryRouter><TimelapseArchive /><Timelapses /></MemoryRouter>
  </QueryClientProvider>)
}
void mount()
