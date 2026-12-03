import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import EnergyTariffSetting from './EnergyTariffSetting'
import { fetchAPI } from '../../api/client'

vi.mock('../../api/client', () => ({ fetchAPI: vi.fn() }))

it('edits weekday prices, removes a band, and clears carbon independently', async () => {
  const defaults = { zone: 'America/New_York', weekday: [], weekend: [], g_co2e_per_kwh: 400 }
  const weekday = [{ start: '07:00', end: '23:00', price: 0.3 }]
  const request = vi.mocked(fetchAPI)
  request.mockResolvedValueOnce(defaults).mockResolvedValueOnce({ ...defaults, weekday })
    .mockResolvedValueOnce(defaults).mockResolvedValueOnce({ ...defaults, g_co2e_per_kwh: null })
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><EnergyTariffSetting /></QueryClientProvider>)
  expect(await screen.findByText(/Farm time zone: America\/New_York/)).toBeInTheDocument()
  const save = () => fireEvent.click(screen.getByRole('button', { name: /Save electricity/ }))
  fireEvent.click(screen.getByRole('button', { name: 'Add Monday to Friday band' }))
  fireEvent.change(screen.getByLabelText('Monday to Friday band 1 price per kWh'), { target: { value: '0.3' } })
  save()
  await waitFor(() => expect(request).toHaveBeenLastCalledWith('/settings/energy-tariff',
    { method: 'PUT', body: JSON.stringify({ weekday, weekend: [] }) }))
  await waitFor(() => expect(screen.getByRole('button', { name: /Save electricity/ })).toBeDisabled())
  fireEvent.click(screen.getByRole('button', { name: 'Remove Monday to Friday band 1' }))
  save()
  await waitFor(() => expect(request).toHaveBeenLastCalledWith('/settings/energy-tariff',
    { method: 'PUT', body: JSON.stringify({ weekday: [], weekend: [] }) }))
  await waitFor(() => expect(screen.getByRole('button', { name: /Save electricity/ })).toBeDisabled())
  fireEvent.change(screen.getByLabelText(/Grid carbon intensity/), { target: { value: '' } })
  save()
  await waitFor(() => expect(request).toHaveBeenLastCalledWith('/settings/energy-tariff',
    { method: 'PUT', body: JSON.stringify({ g_co2e_per_kwh: null }) }))
})
