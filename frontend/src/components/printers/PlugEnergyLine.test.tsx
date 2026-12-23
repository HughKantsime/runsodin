import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { getMqttEnergyReport } from '../../api'
import PlugEnergyLine from './PlugEnergyLine'

const fetchAPI = vi.hoisted(() => vi.fn())
vi.mock('../../api/client', () => ({ fetchAPI }))
vi.mock('../../api', () => import('../../api/printers'))
afterEach(cleanup)

async function mount(data: Awaited<ReturnType<typeof getMqttEnergyReport>>) {
  fetchAPI.mockReset().mockResolvedValue(data)
  const client = new QueryClient()
  const view = render(<QueryClientProvider client={client}><PlugEnergyLine printerId={9} /></QueryClientProvider>)
  await waitFor(() => expect(client.getQueryData(['plug-energy', 9])).toEqual(data))
  expect(fetchAPI).toHaveBeenCalledExactlyOnceWith('/printers/9/plug/mqtt-energy', { quiet: true })
  return view
}

it('shows the last total and watts, including zero', async () => {
  await mount({ topic_set: true, reading: { total_kwh: 2.45, power_w: 0, voltage: 0, current: 0 } })
  expect(await screen.findByText('Last energy total: 2.45 kWh, drawing 0 W now')).toBeInTheDocument()
})

it('does not invent power for a bare counter', async () => {
  await mount({ topic_set: true, reading: { total_kwh: 0, power_w: null, voltage: 0, current: 0 } })
  expect(await screen.findByText(/0 kWh$/)).toBeInTheDocument()
})

it('explains a missing or expired report', async () => {
  await mount({ topic_set: true, reading: null })
  expect(await screen.findByText('No energy report from this plug in the last 10 minutes.')).toBeInTheDocument()
})

it('adds nothing without a meter topic', async () => {
  expect((await mount({ topic_set: false, reading: null })).container).toBeEmptyDOMElement()
})
