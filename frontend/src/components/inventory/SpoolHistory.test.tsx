import wire from '../../test-fixtures/spool-history-wire.json'
import { formatDate } from '../../utils/shared'
import { canAccessPage } from '../../permissions'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { spools } from '../../api/inventory'
import type { Spool } from '../../types'
import SpoolCard from './SpoolCard'
import { EditSpoolModal } from './SpoolEditModals'

vi.mock('./PurchaseEvidenceModal', () => ({ default: () => null }))
vi.mock('../../permissions', () => ({
  canDo: () => false, canAccessPage: vi.fn(() => true), getCurrentUser: () => ({ id: 1, role: 'viewer' }),
}))
afterEach(() => { cleanup(); vi.restoreAllMocks() })

function open(edit = false) {
  const noop = () => {}
  const spool = { id: 7, status: 'active', filament_name: 'Blue', remaining_weight_g: 400 } as Spool
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><MemoryRouter>
    {edit ? <EditSpoolModal spool={spool} onClose={noop} onSave={noop} /> :
      <SpoolCard spool={spool} onLoad={noop} onUnload={noop} onEdit={noop} onArchive={noop} onDry={noop} onUse={noop} />}
  </MemoryRouter></QueryClientProvider>)
  fireEvent.click(screen.getByRole('button', { name: 'History' }))
}

it('loads on demand and retries from the card', async () => {
  vi.spyOn(spools, 'history').mockRejectedValueOnce(new Error('failed')).mockResolvedValue({ rows: [], next_cursor: null })
  open()
  expect(screen.getByRole('status')).toHaveTextContent('Loading history')
  expect(await screen.findByRole('alert')).toHaveTextContent('Could not load history.')
  fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
  expect(await screen.findByText('No recorded changes yet.')).toBeVisible()
})

it('also shows history from Edit Spool', async () => {
  vi.spyOn(spools, 'history').mockResolvedValue({ rows: [], next_cursor: null })
  open(true)
  expect(await screen.findByText('No recorded changes yet.')).toBeVisible()
})

it('renders every recorded kind in server order, local time and whole grams', async () => {
  const history = vi.spyOn(spools, 'history').mockResolvedValueOnce({ ...wire, next_cursor: 'older' })
    .mockRejectedValueOnce(new Error('offline'))
    .mockResolvedValue({ rows: [{ ...wire.rows[5], id: 'edit-1', balance_g: 850, actor: 'Casey' }], next_cursor: null })
  open()
  const rows = await screen.findAllByRole('listitem')
  const labels = ['Printer reported a runout', 'AMS reading 401 g', 'Print used 13 g', 'Recorded use 4 g',
    'Weighed, balance decreased by 7 g', 'Balance decreased by 8 g', 'Manual use 5 g',
    'The AMS reading replaced the set weight of 812 g with 640 g.',
    'RFID assignment undone', 'RFID spool records merged']
  expect(rows).toHaveLength(labels.length)
  rows.forEach((row, index) => {
    expect(row).toHaveTextContent(labels[index])
    expect(row.querySelector('time')).toHaveTextContent(formatDate(wire.rows[index].at))
  })
  expect(rows[7]).toHaveTextContent('The AMS reading differed by more than 10 g and replaced the weight set by the operator.')
  expect(screen.queryByText('Recorded use 0 g')).toBeNull()
  expect(screen.getByRole('link', { name: 'Bracket' })).toHaveAttribute('href', '/jobs?job=51')
  expect(screen.getAllByRole('link', { name: 'P1S-09' })[0]).toHaveAttribute('href', '/printers/9')
  fireEvent.click(screen.getByRole('button', { name: 'Show older' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('Could not load history.')
  expect(screen.getAllByRole('listitem')).toHaveLength(labels.length)
  fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
  expect(await screen.findByText('Balance set to 850 g')).toBeVisible()
  expect(screen.getByText('By Casey')).toBeVisible()
  expect(history).toHaveBeenLastCalledWith(7, 'older')
  expect(screen.queryByRole('button', { name: 'Show older' })).toBeNull()
})

it('keeps permitted names as text if navigation is restricted', async () => {
  vi.mocked(canAccessPage).mockReturnValue(false)
  vi.spyOn(spools, 'history').mockResolvedValue(wire)
  open()
  expect((await screen.findByText('Bracket')).closest('a')).toBeNull()
  expect(screen.getAllByText('P1S-09')[0].closest('a')).toBeNull()
})
