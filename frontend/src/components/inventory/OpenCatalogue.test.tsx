import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { openCatalogue } from '../../api/inventory'
import FilamentCatalogueSettings from '../admin/FilamentCatalogueSettings'
import { EditFilamentModal } from './SpoolEditModals'
import { CreateSpoolModal } from './SpoolModals'

vi.mock('../../permissions', () => ({ canDo: () => true, getCurrentUser: () => ({ role: 'admin', group_id: null }) }))
const header = { loaded: true as const, entry_count: 1, dropped_count: 0, invalid_value_count: 0,
  source: 'upload' as const, loaded_at: '2026-12-02T10:00:00Z', sha256: 'abc' }
const result = { id: 'sky_pla', manufacturer: 'Example', name: 'Sky', material: 'PLA',
  net_weight_g: 750, diameter_mm: 1.75 }
const row = { id: 12, name: 'Sky', brand: 'Example', material: 'PLA', existing: false,
  net_weight_g: 750, empty_spool_weight_g: 180 }
function mount(child: React.ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  client.setQueryData(['auth', 'me'], { id: 1, role: 'admin', group_id: null })
  return render(<QueryClientProvider client={client}>{child}</QueryClientProvider>)
}
beforeEach(() => {
  vi.spyOn(openCatalogue, 'status').mockResolvedValue({ ...header, downloadAllowed: true })
  vi.spyOn(openCatalogue, 'search').mockResolvedValue({ loaded: true, entries: [result] })
  vi.spyOn(openCatalogue, 'add').mockResolvedValue(row)
})
afterEach(() => { cleanup(); vi.restoreAllMocks() })

async function pick() {
  fireEvent.change(await screen.findByLabelText('Search the open filament catalogue'), { target: { value: 'sky pla' } })
  fireEvent.click(await screen.findByRole('button', { name: /Example · Sky · PLA · 750 g · 1.75 mm/ }))
  await waitFor(() => expect(openCatalogue.add).toHaveBeenCalledWith('sky_pla', expect.anything()))
  expect(openCatalogue.search).toHaveBeenCalledWith('sky pla')
}

it('adds the chosen library entry once and displays the saved selection', async () => {
  const close = vi.fn(), save = vi.fn()
  mount(<EditFilamentModal filament={null} onClose={close} onSave={save} />)
  await pick()
  expect(await screen.findByRole('status')).toHaveTextContent('Example · Sky')
  fireEvent.click(screen.getByRole('button', { name: 'Done' }))
  expect(close).toHaveBeenCalledOnce()
  expect(save).not.toHaveBeenCalled()
})

it('selects the added filament and its weights for a new spool', async () => {
  const create = vi.fn()
  mount(<CreateSpoolModal filaments={[]} onClose={vi.fn()} onCreate={create} />)
  await pick()
  await waitFor(() => expect(screen.getByLabelText('Filament')).toHaveValue('12'))
  fireEvent.click(screen.getByRole('button', { name: 'Add Spool' }))
  expect(create).toHaveBeenCalledWith(expect.objectContaining({ filament_id: 12,
    initial_weight_g: 750, spool_weight_g: 180 }), expect.any(String))
})

it('keeps the manual form available with no catalogue', async () => {
  vi.mocked(openCatalogue.status).mockResolvedValue({ loaded: false, downloadAllowed: true })
  mount(<EditFilamentModal filament={null} onClose={vi.fn()} onSave={vi.fn()} />)
  await waitFor(() => expect(openCatalogue.status).toHaveBeenCalled())
  expect(screen.queryByRole('searchbox')).toBeNull()
  expect(screen.getByRole('button', { name: 'Add Filament' })).toBeEnabled()
})

it('loads, downloads and removes from Settings and refreshes the status', async () => {
  const file = new File(['[]'], 'filaments.json')
  vi.spyOn(openCatalogue, 'upload').mockResolvedValue(header)
  vi.spyOn(openCatalogue, 'download').mockImplementation(async () => {
    vi.mocked(openCatalogue.status).mockResolvedValue({ ...header, source: 'fetch', downloadAllowed: true })
    return { ...header, source: 'fetch' }
  })
  vi.spyOn(openCatalogue, 'remove').mockImplementation(async () => {
    vi.mocked(openCatalogue.status).mockResolvedValue({ loaded: false, downloadAllowed: true })
    return { loaded: false }
  })
  mount(<FilamentCatalogueSettings />)
  expect(await screen.findByText(/1 entry · Uploaded/)).toBeVisible()
  expect(screen.getByText('SpoolmanDB, MIT licence')).toBeVisible()
  fireEvent.change(screen.getByLabelText('Upload filaments.json'), { target: { files: [file] } })
  await waitFor(() => expect(openCatalogue.upload).toHaveBeenCalledWith(file))
  const download = screen.getByRole('button', { name: 'Download from SpoolmanDB' })
  await waitFor(() => expect(download).toBeEnabled())
  fireEvent.click(download)
  expect(await screen.findByText(/1 entry · Downloaded/)).toBeVisible()
  const remove = screen.getByRole('button', { name: 'Remove' })
  await waitFor(() => expect(remove).toBeEnabled())
  fireEvent.click(remove)
  expect(await screen.findByText('No catalogue loaded.')).toBeVisible()
  expect(screen.queryByRole('button', { name: 'Remove' })).toBeNull()
})

it('offers upload in ITAR mode and hides download and its network notice', async () => {
  vi.mocked(openCatalogue.status).mockResolvedValue({ ...header, downloadAllowed: false })
  mount(<FilamentCatalogueSettings />)
  await screen.findByText(/1 entry · Uploaded/)
  expect(screen.getByLabelText('Upload filaments.json')).toBeEnabled()
  expect(screen.queryByRole('button', { name: 'Download from SpoolmanDB' })).toBeNull()
  expect(screen.queryByText(/Contacts donkie/)).toBeNull()
})
