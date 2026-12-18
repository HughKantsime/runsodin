import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import StockReliability from './StockReliability'
import { spools, filaments } from '../../api/inventory'
vi.mock('../../permissions', () => ({ canDo: () => true }))
vi.mock('../../api/inventory', () => ({
  spools: { reorder: vi.fn(), setReorderPolicy: vi.fn(), receive: vi.fn() },
  filaments: { list: vi.fn().mockResolvedValue([{ id: 'lib_199', brand: 'Test', name: 'Black', material: 'PLA' }]) },
}))
const row = { material: 'PLA', color: '000000', sealed_rolls: 2, sealed_g: 2000, open_g: 250, total_g: 2250, threshold_g: 3000, reorder: true, shortfall_g: 750 }
function mount(orgId = 1) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  client.setQueryData(['auth', 'me'], { id: 1, group_id: 1, role: 'operator' })
  return render(<QueryClientProvider client={client}><StockReliability orgId={orgId} /></QueryClientProvider>)
}
beforeEach(() => { vi.clearAllMocks(); vi.mocked(spools.reorder).mockResolvedValue([row]); vi.mocked(spools.setReorderPolicy).mockResolvedValue({}); vi.mocked(spools.receive).mockResolvedValue({ spools: [{ id: 201, qr_code: 'SPL-TEST' }] }) })
describe('inventory stock', () => {
  it('shows aggregate stock and saves a material/color threshold', async () => {
    mount()
    expect(await screen.findByText('2 rolls / 2000 g')).toBeTruthy()
    expect(screen.getByText('Order 750 g')).toBeTruthy()
    fireEvent.click(screen.getByLabelText('Set threshold for PLA 000000'))
    fireEvent.change(screen.getByLabelText('Threshold (g)'), { target: { value: '4000' } })
    fireEvent.click(screen.getByText('Save threshold'))
    await waitFor(() => expect(spools.setReorderPolicy).toHaveBeenCalledWith({ material: 'PLA', color: '000000', threshold_g: 4000 }, expect.anything()))
  })
  it('receives into storage and provides printable QR labels', async () => {
    mount()
    fireEvent.click(screen.getByText('Receive rolls'))
    await screen.findByText('Test Black (PLA)')
    fireEvent.change(screen.getByLabelText('Receiving filament'), { target: { value: '199' } })
    fireEvent.change(screen.getByLabelText('Color name'), { target: { value: 'Black' } })
    fireEvent.change(screen.getByLabelText('Storage location'), { target: { value: 'Shelf A' } })
    fireEvent.click(screen.getByText('Receive into storage'))
    expect(await screen.findByText('Open printable labels 1')).toHaveAttribute('href', '/api/spools/labels/batch?spool_ids=201')
    expect(spools.receive).toHaveBeenCalledWith({ filament_id: 199, color_name: 'Black', color_hex: undefined, quantity: 1, initial_weight_g: 1000, storage_location: 'Shelf A', sealed: true }, expect.anything())
  })
  it('does not offer writes while viewing another org', async () => {
    mount(2)
    await screen.findByText('Order 750 g')
    expect(screen.queryByText('Receive rolls')).toBeNull()
    expect(screen.queryByLabelText('Set threshold for PLA 000000')).toBeNull()
  })
  it('shows load errors', async () => {
    vi.mocked(spools.reorder).mockRejectedValue(new Error('unavailable'))
    mount()
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not load reorder stock')
  })
})

afterEach(() => { delete document.documentElement.dataset.themeFamily })
it.each(['classic', 'foundry'])('%s labels stock and receiving materials while saving raw policy codes', async family => {
  document.documentElement.dataset.themeFamily = family
  const materials = ['PPS_CF', 'PETG_CF', 'NYLON_CF']
  vi.mocked(spools.reorder).mockResolvedValue(materials.map(material => ({ ...row, material })))
  vi.mocked(filaments.list).mockResolvedValue(materials.map((material, id) => ({ id: `lib_${id}`, brand: 'Test', name: 'Black', material })) as any)
  mount()
  await screen.findByText('PPS-CF')
  for (const material of materials) {
    const label = material.replace('_', '-')
    expect(screen.getByRole('cell', { name: label })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: `Set threshold for ${label} 000000` }))
    fireEvent.click(screen.getByText('Save threshold'))
    await waitFor(() => expect(spools.setReorderPolicy).toHaveBeenCalledWith({ material, color: '000000', threshold_g: 3000 }, expect.anything()))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  }
  fireEvent.click(screen.getByText('Receive rolls'))
  for (const material of materials) expect(await screen.findByRole('option', { name: `Test Black (${material.replace('_', '-')})` })).toBeInTheDocument()
})

it('remembers the open section and counts only shortages, with the swatch, name and code together', async () => {
  localStorage.removeItem('odin-spools-reorder')
  vi.mocked(spools.reorder).mockResolvedValue([{ ...row, color_name: 'Ink' }, { ...row, color: 'FFFFFF', reorder: false }])
  const first = mount()
  const summary = await screen.findByText('Stock to reorder (1)')
  expect(summary.closest('details')).not.toHaveAttribute('open')
  fireEvent.click(summary)
  expect(screen.getByText('Ink').closest('td')).toHaveTextContent('#000000')
  expect(screen.getByText('Ink').closest('td')?.querySelector('[aria-hidden]')).toHaveStyle({ backgroundColor: '#000000' })
  await waitFor(() => expect(localStorage.getItem('odin-spools-reorder')).toBe('open'))
  first.unmount()
  mount()
  expect((await screen.findByText('Stock to reorder (1)')).closest('details')).toHaveAttribute('open')
  localStorage.removeItem('odin-spools-reorder')
})

it('matches stock colours without a material and across case while leaving ambiguous shades blank', async () => {
  vi.mocked(spools.reorder).mockResolvedValue([
    { ...row, material: 'Unknown', color: 'sky' }, { ...row, material: 'pla', color: ' Ink ' },
    { ...row, color: 'Sand' },
  ])
  const inventory = [
    { color_name: 'Sky', color_hex: '336699' },
    { filament_material: ' PLA ', color_name: 'ink', color_hex: '#222222' },
    { filament_material: 'PLA', color_name: 'sand', color_hex: '#CCCCCC' },
    { filament_material: 'pla', color_name: 'SAND', color_hex: '#FFFFFF' },
  ]
  render(<QueryClientProvider client={new QueryClient()}><StockReliability inventory={inventory as any} /></QueryClientProvider>)
  expect((await screen.findByText('sky')).closest('td')).toHaveTextContent('#336699')
  expect(screen.getByText('Ink').closest('td')).toHaveTextContent('#222222')
  expect(screen.getByText('Sand').closest('td')).not.toHaveTextContent('#')
})
