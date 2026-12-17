import '../test/preloadLocales'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { I18nProvider } from '../contexts/I18nContext'
import Spools from '../pages/inventory/Spools'
import { bulkOps, spools } from '../api'
import { translator, type Locale } from './translate'

vi.mock('../permissions', () => ({ canDo: () => true, getCurrentUser: () => ({ role: 'admin' }) }))
vi.mock('../api', async original => ({
  ...await original<object>(),
  fetchAPI: vi.fn(async () => ({})),
  spools: { lookupByTag: vi.fn() },
  bulkOps: { spools: vi.fn() },
}))

let client: QueryClient
function mount(locale: Locale) {
  localStorage.setItem('odin-locale', locale)
  client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false, staleTime: Infinity } } })
  const spool = { id: 7, filament_name: 'Amber {name}', filament_brand: 'ODIN', filament_material: 'PLA',
    status: 'active', remaining_weight_g: 25, initial_weight_g: 500, org_write_allowed: true }
  for (const status of ['active', 'all']) client.setQueryData(['spools', status, null], [spool])
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/spools']}>
    <I18nProvider><Spools /></I18nProvider>
  </MemoryRouter></QueryClientProvider>)
  return translator(locale)
}

afterEach(() => {
  cleanup()
  client.clear()
  localStorage.removeItem('odin-locale')
  vi.clearAllMocks()
})

for (const locale of ['de', 'ja'] as const) {
  it(`shows ${locale} spool actions and opens the edit form with the direct weight warning`, () => {
    const t = mount(locale)
    expect(screen.getByText('ODIN Amber {name}')).toBeVisible()
    expect(screen.getByRole('progressbar', { name: t('printers.progress') })).toBeVisible()
    expect(screen.getByTitle(t('spools.record'))).toHaveTextContent(t('spools.use'))
    expect(screen.getByTitle(t('spools.load_tip'))).toHaveTextContent(t('spools.load'))
    expect(screen.getByText(t('spools.active_status'), { selector: 'span' })).toBeVisible()
    fireEvent.click(screen.getByTitle(t('spools.edit')))
    const dialog = within(screen.getByRole('dialog', { name: t('spoolForm.edit_title') }))
    expect(dialog.getByLabelText(t('spoolForm.remaining_weight'))).toHaveValue(25)
    expect(dialog.getByText(t('spoolForm.direct'))).toBeVisible()
    expect(dialog.getByText(t('spoolForm.core_help'))).toBeVisible()
    expect(dialog.getByRole('button', { name: t('common.save') })).toBeVisible()
  })

  it(`confirms deletion in ${locale} and sends the original action and spool ID`, async () => {
    const t = mount(locale)
    vi.mocked(bulkOps.spools).mockResolvedValue({ status: 'ok', affected: 1, skipped: [] })
    fireEvent.click(screen.getByLabelText(t('common.select_all')))
    fireEvent.click(screen.getByRole('button', { name: t('common.delete') }))
    const dialog = within(screen.getByRole('alertdialog'))
    expect(dialog.getByText(t('spools.delete', { count: 1 }))).toBeVisible()
    expect(dialog.getByText(t('common.cancel'))).toBeVisible()
    fireEvent.click(dialog.getByRole('button', { name: t('common.delete') }))
    await vi.waitFor(() => expect(bulkOps.spools).toHaveBeenCalledWith([7], 'delete'))
  })

  it(`offers tag search and reader controls in ${locale}`, async () => {
    vi.mocked(spools.lookupByTag).mockRejectedValue(Object.assign(new Error('Unknown'), { status: 404 }))
    const t = mount(locale)
    fireEvent.click(screen.getByRole('button', { name: t('spools.find') }))
    const dialog = within(screen.getByRole('dialog', { name: t('spools.find') }))
    expect(dialog.getByLabelText(t('spoolTag.uid'))).toHaveAttribute('placeholder', t('spoolTag.example'))
    expect(dialog.getByRole('button', { name: t('spoolTag.find') })).toBeVisible()
    expect(dialog.getByText(t('spoolTag.last'))).toBeVisible()
    fireEvent.change(dialog.getByLabelText(t('spoolTag.uid')), { target: { value: '04:AF' } })
    fireEvent.click(dialog.getByRole('button', { name: t('spoolTag.find') }))
    await dialog.findByText('04:AF')
    expect(dialog.getByText('04:AF').parentElement).toHaveTextContent(t('spoolTag.missing', { uid: '04:AF' }))
    expect(spools.lookupByTag).toHaveBeenCalledWith('04:AF')
  })
}
