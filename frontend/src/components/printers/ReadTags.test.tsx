import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { fetchAPI } from '../../api/client'
import { canDo } from '../../permissions'
import PrinterCard from './PrinterCard'
import TraySettings from './TraySettings'

vi.mock('../../api/client', () => ({ fetchAPI: vi.fn() }))
vi.mock('../../permissions', () => ({
  canDo: vi.fn(), canAccessPage: () => false, getCurrentUser: () => ({ id: 1, role: 'operator' }),
}))

const printer = {
  id: 9, name: 'Printer', api_type: 'bambu', api_host: 'printer.test', has_api_key: true,
  gcode_state: 'IDLE', tags: [], filament_slots: [2, 17].map(slot_number => ({ slot_number, filament_type: 'PLA' })),
}
function controls(changes = {}) {
  const current = { ...printer, ...changes }
  const sync = vi.fn()
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { enabled: false } } })}>
    <PrinterCard printer={current as any} allFilaments={[]} spools={[]} onEdit={vi.fn()} onDelete={vi.fn()}
      onUpdateSlot={vi.fn()} onToggleActive={vi.fn()} onSyncAms={sync} />
    <TraySettings printerId={current.id} printer={current} />
  </QueryClientProvider>)
  return sync
}
beforeEach(() => {
  vi.mocked(canDo).mockImplementation(action => action === 'printers.edit' || action === 'printers.slots')
  vi.mocked(fetchAPI).mockReset()
})
afterEach(cleanup)

it('reads a known AMS HT slot with the keyboard without submitting tray settings', async () => {
  const user = userEvent.setup()
  const message = 'The printer is reading slot 17 again. The spool details update when it reports back.'
  let finish: (value: unknown) => void
  vi.mocked(fetchAPI).mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
  controls()
  await user.selectOptions(screen.getByRole('combobox', { name: 'Spool tag' }), '17')
  await user.tab()
  const button = screen.getByRole('button', { name: 'Read tag again' })
  expect(button).toHaveFocus()
  await user.keyboard('{Enter}')
  expect(button).toBeDisabled()
  expect(screen.getByText('Waiting for the printer…').closest('[role=status]')).toBeTruthy()
  expect(fetchAPI).toHaveBeenCalledWith('/printers/9/ams/refresh', expect.objectContaining({
    method: 'POST', body: JSON.stringify({ slot_number: 17 }),
  }))
  finish!({ success: true, message })
  expect(await screen.findByText(message)).toBeVisible()
  expect(button).toBeEnabled()
})

it.each([
  [true, 'The printer is reading all 2 slots again.'],
  [false, 'The printer agreed to read 1 of 2 slots. Some slots had no answer.'],
])('shows the all-slot response, success %s, separately from Sync AMS', async (success, message) => {
  vi.mocked(fetchAPI).mockResolvedValueOnce({ success, message })
  const sync = controls()
  expect(screen.getByText(/Sync AMS/)).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: 'Read all tags again' }))
  expect(await screen.findByText(message)).toBeVisible()
  expect(fetchAPI).toHaveBeenCalledWith('/printers/9/ams/refresh', { method: 'POST', quiet: true })
  expect(sync).not.toHaveBeenCalled()
})

it.each(['The printer did not answer.', 'The printer refused to read the tag.'])('announces %s', async message => {
  vi.mocked(fetchAPI).mockRejectedValueOnce(new Error(message))
  controls()
  fireEvent.click(screen.getByRole('button', { name: 'Read tag again' }))
  expect((await screen.findByText(message)).closest('[role=status]')).toBeTruthy()
  expect(screen.getByRole('button', { name: 'Read tag again' })).toBeEnabled()
})

it.each(['PRINTING', 'RUNNING', 'PAUSED', 'PAUSE'])('explains why both controls are disabled during %s', state => {
  controls({ gcode_state: state })
  const buttons = screen.getAllByRole('button', { name: /^Read .*again$/ })
  expect(buttons).toHaveLength(2)
  for (const button of buttons) {
    expect(button).toBeDisabled()
    expect(button).toHaveAccessibleDescription(/Wait until the print has finished/)
    fireEvent.click(button)
  }
  expect(fetchAPI).not.toHaveBeenCalled()
})

it.each([{ api_type: 'anycubic_lan' }, { api_type: 'moonraker' }, { model: 'H3C' }, { machine_type: 'P3C' },
  { unidentified_rack: true }, { org_write_allowed: false }, { shared: true }, { filament_slots: [] },
])('hides both tag controls for %o', changes => {
  controls(changes)
  expect(screen.queryByRole('button', { name: /^Read .*again$/ })).toBeNull()
})

it('requires printer edit permission even with slot permission', () => {
  vi.mocked(canDo).mockImplementation(action => action === 'printers.slots')
  controls()
  expect(screen.getByText(/Sync AMS/)).toBeVisible()
  expect(screen.queryByRole('button', { name: /^Read .*again$/ })).toBeNull()
})
