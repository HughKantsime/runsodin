import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, expect, it, vi } from 'vitest'
import { fetchAPI } from '../../api/client'
import InvoiceTaxSetting from './InvoiceTaxSetting'

vi.mock('../../api/client', () => ({ fetchAPI: vi.fn() }))
const hasFeature = vi.hoisted(() => vi.fn())
vi.mock('../../LicenseContext', () => ({ useLicense: () => ({ hasFeature }) }))
afterEach(() => { cleanup(); vi.resetAllMocks() })

const off = { label: '', rate_percent: null }
const saved = { label: 'Sales tax', rate_percent: 8.25 }

function mount(orders = true) {
  hasFeature.mockImplementation(key => orders && key === 'orders')
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const { container } = render(<QueryClientProvider client={client}><InvoiceTaxSetting /></QueryClientProvider>)
  return { client, container }
}

it('loads the saved name and rate, then removes the tax line', async () => {
  vi.mocked(fetchAPI).mockResolvedValueOnce(saved).mockResolvedValueOnce(off)
  mount()
  const name = await screen.findByLabelText('Tax name')
  const rate = screen.getByLabelText('Rate (%)')
  expect(fetchAPI).toHaveBeenCalledWith('/orders/invoice-tax')
  expect(name).toHaveValue('Sales tax')
  expect(rate).toHaveValue(8.25)
  const remove = screen.getByRole('button', { name: 'Remove' })
  fireEvent.click(remove)
  await waitFor(() => expect(name).toHaveValue(''))
  expect(rate).toHaveValue(null)
  expect(remove).toBeDisabled()
  expect(fetchAPI).toHaveBeenLastCalledWith('/orders/invoice-tax', { method: 'PUT', body: JSON.stringify(off) })
})

it('saves a numeric rate and trims the name', async () => {
  vi.mocked(fetchAPI).mockResolvedValueOnce(off).mockResolvedValueOnce(saved)
  mount()
  expect(screen.getByRole('status')).toBeVisible()
  const name = await screen.findByPlaceholderText('VAT')
  expect(screen.getByRole('heading', { name: 'Invoice tax' })).toBeVisible()
  expect(screen.getByRole('button', { name: 'Remove' })).toBeDisabled()
  fireEvent.change(name, { target: { value: ' Sales tax ' } })
  fireEvent.change(screen.getByLabelText('Rate (%)'), { target: { value: '8.25' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save' }))
  await waitFor(() => expect(name).toHaveValue('Sales tax'))
  expect(fetchAPI).toHaveBeenLastCalledWith('/orders/invoice-tax', { method: 'PUT', body: JSON.stringify(saved) })
  expect(screen.getByRole('button', { name: 'Remove' })).toBeEnabled()
})

it('shows a save error and keeps the draft', async () => {
  vi.mocked(fetchAPI).mockResolvedValueOnce(saved).mockRejectedValueOnce(new Error('Permission denied'))
  mount()
  const rate = await screen.findByLabelText('Rate (%)')
  fireEvent.change(rate, { target: { value: '20' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('Permission denied')
  expect(rate).toHaveValue(20)
})

it('shows a load error without offering an empty setting to save', async () => {
  vi.mocked(fetchAPI).mockRejectedValueOnce(new Error('Could not load invoice tax'))
  mount()
  expect(await screen.findByRole('alert')).toHaveTextContent('Could not load invoice tax')
  expect(screen.queryByRole('button', { name: 'Save' })).toBeNull()
})

it('stays hidden without orders while loading and when no tax is saved', async () => {
  vi.mocked(fetchAPI).mockResolvedValueOnce(off)
  const { client, container } = mount(false)
  expect(fetchAPI).toHaveBeenCalledWith('/orders/invoice-tax')
  expect(container).toBeEmptyDOMElement()
  await waitFor(() => expect(client.getQueryData(['invoice-tax'])).toEqual(off))
  expect(container).toBeEmptyDOMElement()
})

it('stays hidden without orders when loading fails', async () => {
  vi.mocked(fetchAPI).mockRejectedValueOnce(new Error('Could not load invoice tax'))
  const { client, container } = mount(false)
  await waitFor(() => expect(client.getQueryState(['invoice-tax'])?.status).toBe('error'))
  expect(container).toBeEmptyDOMElement()
})

it('shows a saved tax without orders until it is removed', async () => {
  vi.mocked(fetchAPI).mockResolvedValueOnce(saved).mockResolvedValueOnce(off)
  const { container } = mount(false)
  expect(await screen.findByLabelText('Tax name')).toHaveValue('Sales tax')
  expect(screen.getByLabelText('Rate (%)')).toHaveValue(8.25)
  fireEvent.click(screen.getByRole('button', { name: 'Remove' }))
  await waitFor(() => expect(container).toBeEmptyDOMElement())
  expect(fetchAPI).toHaveBeenLastCalledWith('/orders/invoice-tax', { method: 'PUT', body: JSON.stringify(off) })
})
