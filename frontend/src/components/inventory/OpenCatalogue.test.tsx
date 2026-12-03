import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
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
  const view = render(child, { wrapper: ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider> })
  return { ...view, client }
}
beforeEach(() => {
  vi.spyOn(openCatalogue, 'status').mockResolvedValue({ ...header, download_allowed: true })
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

it('keeps existing and newly refetched library selections and resets missing weights', async () => {
  const create = vi.fn()
  const existing = [{ ...row, id: 'lib_12' }]
  const form = (filaments: typeof existing) => <CreateSpoolModal filaments={filaments} onClose={vi.fn()} onCreate={create} />
  const { rerender } = mount(form(existing))
  vi.mocked(openCatalogue.add).mockResolvedValueOnce({ ...row, existing: true })
  await pick()
  const selected = screen.getByLabelText('Filament')
  await waitFor(() => expect(selected).toHaveDisplayValue('Example - Sky (PLA)'))
  fireEvent.click(screen.getByRole('button', { name: 'Add Spool' }))
  expect(create).toHaveBeenLastCalledWith(expect.objectContaining({
    filament_id: 12, initial_weight_g: 750, spool_weight_g: 180,
  }), expect.any(String))

  const second = { ...row, id: 13, name: 'Cloud', net_weight_g: null, empty_spool_weight_g: null }
  vi.mocked(openCatalogue.search).mockResolvedValue({ loaded: true, entries: [{ ...result, id: 'cloud', name: 'Cloud' }] })
  vi.mocked(openCatalogue.add).mockResolvedValue(second)
  fireEvent.change(screen.getByLabelText('Search the open filament catalogue'), { target: { value: 'cloud' } })
  fireEvent.click(await screen.findByRole('button', { name: /Example · Cloud/ }))
  await waitFor(() => expect(selected).toHaveValue('13'))
  rerender(form([...existing, { ...row, id: 'lib_13', name: 'Cloud' }]))
  expect(selected).toHaveDisplayValue('Example - Cloud (PLA)')
  expect(screen.getAllByRole('option', { name: 'Example - Cloud (PLA)' })).toHaveLength(1)
  fireEvent.click(screen.getByRole('button', { name: 'Add Spool' }))
  expect(create).toHaveBeenLastCalledWith(expect.objectContaining({
    filament_id: 13, initial_weight_g: 1000, spool_weight_g: 250,
  }), expect.any(String))
})

it('waits 250 ms after typing and ignores late results from an older search', async () => {
  let finishOld!: (value: Awaited<ReturnType<typeof openCatalogue.search>>) => void
  vi.mocked(openCatalogue.search).mockImplementationOnce(() => new Promise(resolve => { finishOld = resolve }))
  mount(<EditFilamentModal filament={null} onClose={vi.fn()} onSave={vi.fn()} />)
  const input = await screen.findByRole('searchbox')
  vi.useFakeTimers()
  const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
  try {
    fireEvent.change(input, { target: { value: 'o' } })
    await advance(100)
    fireEvent.change(input, { target: { value: 'old' } })
    await advance(249)
    expect(openCatalogue.search).not.toHaveBeenCalled()
    await advance(1)
    expect(openCatalogue.search).toHaveBeenCalledWith('old')
    fireEvent.change(input, { target: { value: 'sky' } })
    await advance(250)
    await advance(1)
    expect(screen.getByRole('button', { name: /Example · Sky/ })).toBeVisible()
    await act(async () => finishOld({ loaded: true, entries: [{ ...result, name: 'Old' }] }))
    await advance(1)
    expect(screen.queryByRole('button', { name: /Example · Old/ })).toBeNull()
    expect(screen.getByRole('button', { name: /Example · Sky/ })).toBeVisible()
    expect(openCatalogue.search).toHaveBeenCalledTimes(2)
  } finally {
    vi.useRealTimers()
  }
})

it('keeps the manual form available with no catalogue', async () => {
  vi.mocked(openCatalogue.status).mockResolvedValue({ loaded: false, download_allowed: true })
  const save = vi.fn()
  const { client } = mount(<EditFilamentModal filament={null} onClose={vi.fn()} onSave={save} />)
  await waitFor(() => expect(client.getQueryData(['open-catalogue'])).toEqual({ loaded: false, download_allowed: true }))
  expect(openCatalogue.status).toHaveBeenCalledOnce()
  expect(screen.queryByRole('searchbox')).toBeNull()
  fireEvent.change(screen.getByPlaceholderText('Bambu Lab, Polymaker, eSUN...'), { target: { value: 'Manual brand' } })
  fireEvent.change(screen.getByPlaceholderText('Matte Black, Silk Gold...'), { target: { value: 'Manual name' } })
  fireEvent.click(screen.getByRole('button', { name: 'Add Filament' }))
  expect(save).toHaveBeenCalledWith(expect.objectContaining({ brand: 'Manual brand', name: 'Manual name' }))
})

it('loads, downloads and removes from Settings and refreshes the status', async () => {
  const file = new File(['[]'], 'filaments.json')
  vi.spyOn(openCatalogue, 'upload').mockResolvedValue(header)
  vi.spyOn(openCatalogue, 'download').mockImplementation(async () => {
    vi.mocked(openCatalogue.status).mockResolvedValue({ ...header, source: 'fetch', download_allowed: true })
    return { ...header, source: 'fetch' }
  })
  vi.spyOn(openCatalogue, 'remove').mockImplementation(async () => {
    vi.mocked(openCatalogue.status).mockResolvedValue({ loaded: false, download_allowed: true })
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
  vi.mocked(openCatalogue.status).mockResolvedValue({ ...header, download_allowed: false })
  mount(<FilamentCatalogueSettings />)
  await screen.findByText(/1 entry · Uploaded/)
  expect(screen.getByLabelText('Upload filaments.json')).toBeEnabled()
  expect(screen.queryByRole('button', { name: 'Download from SpoolmanDB' })).toBeNull()
  expect(screen.queryByText(/Contacts donkie/)).toBeNull()
})

it('explains how to recover a corrupt catalogue', async () => {
  vi.mocked(openCatalogue.status).mockResolvedValue({ loaded: false, corrupt: true, download_allowed: true })
  mount(<FilamentCatalogueSettings />)
  expect(await screen.findByText('The stored catalogue could not be read. Load it again.')).toBeVisible()
  expect(screen.getByLabelText('Upload filaments.json')).toBeEnabled()
})

it('rejects an upload over 16 MB before sending it', async () => {
  const file = new File([], 'large.json')
  Object.defineProperty(file, 'size', { value: 16 * 1024 * 1024 + 1 })
  const upload = vi.spyOn(openCatalogue, 'upload').mockResolvedValue(header)
  mount(<FilamentCatalogueSettings />)
  fireEvent.change(screen.getByLabelText('Upload filaments.json'), { target: { files: [file] } })
  expect(await screen.findByRole('alert')).toHaveTextContent('Choose a catalogue file of 16 MB or less.')
  expect(upload).not.toHaveBeenCalled()
})
