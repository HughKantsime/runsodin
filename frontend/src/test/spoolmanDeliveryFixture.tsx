import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { DeliveryCount, SpoolDeliveries } from '../components/inventory/SpoolmanDeliveries'

createRoot(document.getElementById('root')!).render(<QueryClientProvider client={new QueryClient()}>
  <DeliveryCount audience="admin" />
  <SpoolDeliveries spoolId={7} count={1} />
</QueryClientProvider>)
