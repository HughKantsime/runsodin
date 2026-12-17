import '../test/preloadLocales'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { I18nProvider } from '../contexts/I18nContext'
import { DisplayCurrency } from '../contexts/DisplayCurrency'
import Consumables from '../pages/inventory/Consumables'
import Overlay from '../pages/dashboard/Overlay'
import { translator } from './translate'

const adjust = vi.hoisted(() => vi.fn())
vi.mock('../api', () => ({ consumables: { adjust } }))
vi.mock('../permissions', () => ({ canDo: (permission: string) => permission !== 'products.edit' }))

afterEach(() => {
  cleanup()
  localStorage.removeItem('odin-locale')
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

for (const locale of ['de', 'ja'] as const) {
  const t = translator(locale)
  it(`keeps quantities and operation codes intact in ${locale}`, async () => {
    localStorage.setItem('odin-locale', locale)
    const client = new QueryClient({ defaultOptions: { queries: { enabled: false } } })
    client.setQueryData(['consumables', ''], [
      { id: 1, name: 'Fasteners', current_stock: 1, unit: 'box', cost_per_unit: 3.5, status: 'active' },
      { id: 2, name: 'Gasket', current_stock: 2, unit: 'constructor', status: 'active' },
    ])
    render(<QueryClientProvider client={client}><DisplayCurrency.Provider value="EUR">
      <I18nProvider localOnly><Consumables /></I18nProvider>
    </DisplayCurrency.Provider></QueryClientProvider>)
    expect(screen.getByText('constructor')).toBeInTheDocument()
    expect(screen.getAllByText(locale === 'de' ? 'EUR 3,50' : 'EUR 3.50')).toHaveLength(2)
    fireEvent.click(screen.getAllByTitle(t('supply.adjust_stock'))[0])
    expect(screen.getByText(t('supply.current', { name: 'Fasteners', quantity: 1, unit: t('supply.box', { count: 1 }) }))).toBeVisible()
    fireEvent.change(screen.getByRole('spinbutton'), { target: { value: '200' } })
    fireEvent.click(screen.getByRole('button', { name: t('supply.adjust') }))
    expect(adjust).not.toHaveBeenCalled()
    expect(screen.getByText(t('supply.large', { quantity: 200, unit: t('supply.box', { count: 200 }) }))).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: t('supply.adjust') }))
    await waitFor(() => expect(adjust).toHaveBeenCalledWith(1, { quantity: 200, type: 'restock', notes: '' }))
  })

  it.each(['FINISH', 'NEW_firmware'])('renders the public overlay state %s in ' + locale, async state => {
    localStorage.setItem('odin-locale', locale)
    vi.stubGlobal('fetch', vi.fn(async () => Response.json({ printer_name: 'Workshop', gcode_state: state })))
    render(<MemoryRouter initialEntries={['/overlay/1']}><I18nProvider localOnly>
      <Routes><Route path="/overlay/:printerId" element={<Overlay />} /></Routes>
    </I18nProvider></MemoryRouter>)
    expect(await screen.findByTestId('overlay-status')).toHaveTextContent(state === 'FINISH' ? t('display.complete') : state)
    expect(screen.getByTestId('overlay-printer-name')).toHaveTextContent('Workshop')
  })
}

it.each(['en', 'de'] as const)('preserves empty stock and handles custom units in %s', locale => {
  localStorage.setItem('odin-locale', locale)
  const client = new QueryClient({ defaultOptions: { queries: { enabled: false } } })
  client.setQueryData(['consumables', ''], [
    { id: 1, name: 'Tape', current_stock: 4, unit: 'roll', status: 'active' },
    { id: 2, name: 'Wire', current_stock: null, unit: 'meter', status: 'active' },
  ])
  render(<QueryClientProvider client={client}><I18nProvider localOnly><Consumables /></I18nProvider></QueryClientProvider>)
  const t = translator(locale)
  const row = screen.getByText('Wire').closest('tr')!
  expect(row).not.toHaveTextContent(/\b0\b/)
  fireEvent.click(screen.getAllByTitle(t('supply.adjust_stock'))[0])
  expect(screen.getByText(t('supply.current', { name: 'Tape', quantity: 4, unit: locale === 'en' ? 'rolls' : 'roll' }))).toBeVisible()
})
