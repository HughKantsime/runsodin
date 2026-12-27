import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import Timeline from '../pages/jobs/Timeline'
import { refreshPermissions } from '../permissions'

async function mount() {
  await refreshPermissions()
  const start = new Date()
  start.setHours(0, 0, 0, 0)
  const iso = (minute: number) => new Date(+start + minute * 60000).toISOString()
  const printers = Array.from({ length: 12 }, (_, i) => ({
    id: i + 1, name: ['West', 'East', 'South'][i] || `Printer ${i + 1}`,
  }))
  const booking = (id: number, printer_id: number, holder: string, from: number, to: number) => ({
    id, printer_id, holder, starts_at: iso(from), ends_at: iso(to),
  })
  const data = { reservations_enabled: true, farm_timezone: 'UTC',
    slots: [
      { printer_id: 1, job_id: 1, item_name: 'Bracket', status: 'printing', start: iso(0), end: iso(60) },
      { printer_id: 1, job_id: 2, item_name: 'Hinge', status: 'scheduled', start: iso(60), end: iso(180) },
    ],
    reservations: [booking(2, 2, 'Class', 61, 120), booking(1, 2, 'Workshop', -15, 60),
      booking(3, 3, 'All week', 0, 7 * 1440)],
  }
  const client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } })
  client.setQueryData(['printers', 'active'], printers)
  client.setQueryData(['printers', 'active', 2, null], printers)
  client.setQueryData(['timeline', iso(0), 7], data)
  client.setQueryData(['timeline', 'foundry', +start, 12], data)
  createRoot(document.getElementById('root')!).render(<QueryClientProvider client={client}>
    <MemoryRouter><Timeline /></MemoryRouter>
  </QueryClientProvider>)
}
void mount()
