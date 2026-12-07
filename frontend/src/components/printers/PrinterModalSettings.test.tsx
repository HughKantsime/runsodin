import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import PrinterModal from './PrinterModal'
vi.mock('../../permissions', () => ({ canDo: () => true }))
const printer = { id: 199, name: 'synthetic', model: 'P1S', slot_count: 4, api_type: 'bambu', tags: ['existing'], timelapse_enabled: true }
afterEach(cleanup)
function modal(extra = {}) {
 const submit = vi.fn()
 render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={submit} printer={{ ...printer, ...extra }} />)
 return submit
}
it('adds a trimmed unique tag without submitting, removes it and preserves the remaining tags', () => {
 const submit = modal()
 const input = screen.getByPlaceholderText('Type a tag and press Enter')
 for (const value of ['  new  ', 'new']) {
  fireEvent.change(input, { target: { value } }); fireEvent.keyDown(input, { key: 'Enter' })
 }
 expect(submit).not.toHaveBeenCalled()
 expect(screen.getAllByText('new')).toHaveLength(1)
 fireEvent.click(screen.getByText('existing').querySelector('button')!)
 fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
 expect(submit).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ tags: ['new'], timelapse_enabled: true }), 199)
})
it('explicitly saves a disabled timelapse setting', () => {
 const submit = modal()
 fireEvent.click(screen.getByRole('checkbox', { name: 'Enable timelapse recording' }))
 fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
 expect(submit).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ timelapse_enabled: false }), 199)
})
it('does not clear an unchanged masked camera configuration when editing tags', () => {
 const submit = modal({ camera_url: 'rtsp://synthetic:***@192.0.2.1/live' })
 fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
 expect(submit).toHaveBeenCalledOnce()
 expect(submit.mock.calls[0][0]).not.toHaveProperty('camera_url')
})
it.each([
 ['bambu', 'Unknown', true], ['bambu', 'H3C', true], ['bambu', 'H3C', false],
 ['bambu', 'P2S', true], ['moonraker', 'Klipper', true],
])('omits an empty camera URL on save for %s %s with enabled=%s', (api_type, model, camera_enabled) => {
 const submit = modal({ api_type, model, camera_url: null, camera_enabled })
 if (model === 'H3C') expect(screen.getByText('Leave blank to use the printer’s built-in camera. For a separate camera, enter its rtsp:// or rtsps:// address.')).toBeInTheDocument()
 fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
 expect(submit).toHaveBeenCalledOnce()
 expect(submit.mock.calls[0][0]).not.toHaveProperty('camera_url')
 expect(submit.mock.calls[0][0]).not.toHaveProperty('camera_enabled')
})
it.each([null, 'http://***@192.0.2.80/stream'])('renames a printer with an unavailable camera (%s)', camera_url => {
 const submit = modal({ camera_source: null, camera_url })
 expect(screen.getByPlaceholderText('e.g. rtsp://192.168.1.50/live')).toHaveValue(camera_url || '')
 fireEvent.change(screen.getByDisplayValue('synthetic'), { target: { value: 'Renamed' } })
 fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
 expect(submit).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ name: 'Renamed' }), 199)
 expect(submit.mock.calls[0][0]).not.toHaveProperty('camera_url')
})
it.each(['', 'http://192.0.2.2/webcam/?action=stream'])('saves an explicit camera replacement or removal %s', value => {
 const submit = modal({ api_type: 'moonraker', model: 'Voron', camera_url: 'rtsp://synthetic:***@192.0.2.1/live' })
 fireEvent.change(screen.getByPlaceholderText('e.g. rtsp://192.168.1.50/live'), { target: { value } })
 fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
 expect(submit.mock.calls[0][0].camera_url).toBe(value || null)
})
it('blocks changed redacted camera input without echoing it and resets on printer switch', () => {
 const submit = vi.fn()
 const props = { isOpen: true, onClose: vi.fn(), onSubmit: submit }
 const view = render(<PrinterModal {...props} printer={{ ...printer, camera_url: 'rtsp://synthetic:***@192.0.2.1/live' }} />)
 fireEvent.change(screen.getByPlaceholderText('e.g. rtsp://192.168.1.50/live'), { target: { value: 'rtsp://synthetic:***@192.0.2.2/changed' } })
 fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
 expect(submit).not.toHaveBeenCalled()
 expect(screen.getByRole('alert')).toHaveTextContent('Enter a complete replacement camera URL or clear the field.')
 expect(screen.getByRole('alert')).not.toHaveTextContent('192.0.2.2')
 view.rerender(<PrinterModal {...props} printer={{ ...printer, id: 200, camera_url: 'rtsp://synthetic:***@192.0.2.3/live' }} />)
 expect(screen.queryByRole('alert')).not.toBeInTheDocument()
 fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
 expect(submit).toHaveBeenCalledOnce()
 expect(submit.mock.calls[0][0]).not.toHaveProperty('camera_url')
 expect(submit.mock.calls[0][1]).toBe(200)
})
it('accepts Anycubic LAN with IP only and omits credentials left from another protocol', () => {
 const submit = modal({ api_type: 'bambu', api_key: 'synthetic-serial|synthetic-code', api_host: '192.0.2.49' })
 const protocol = screen.getByRole('option', { name: 'Anycubic LAN (monitor only)' }).closest('select')!
 fireEvent.change(protocol, { target: { value: 'anycubic_lan' } })
 expect(screen.queryByPlaceholderText('Moonraker API key (if required)')).not.toBeInTheDocument()
 expect(screen.getByText(/credentials refresh automatically/)).toBeInTheDocument()
 fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
 expect(submit).not.toHaveBeenCalled() // the protocol changed and was not tested: the form asks first
 fireEvent.click(screen.getByRole('button', { name: 'Save anyway' }))
 expect(submit).toHaveBeenCalledOnce()
 expect(submit.mock.calls[0][0]).toMatchObject({ api_type: 'anycubic_lan', api_host: '192.0.2.49' })
 expect(submit.mock.calls[0][0]).not.toHaveProperty('api_key')
})
it.each(['P1P', 'P1S', 'A1', 'A1 Mini'])('preserves the auto camera when saving %s', model => {
 const submit = modal({ model, camera_source: 'auto', camera_url: 'bambu-chamber://auto' })
 expect(screen.getByPlaceholderText('e.g. rtsp://192.168.1.50/live')).toHaveValue('')
 expect(screen.getByText(/1 frame every 2 seconds/)).toHaveTextContent("one of the printer's two camera connections")
 fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
 expect(submit).toHaveBeenCalledOnce()
 expect(submit.mock.calls[0][0]).not.toHaveProperty('camera_url')
})
it('allows an external camera to override the automatic chamber camera', () => {
 const submit = modal({ camera_source: 'auto', camera_url: 'bambu-chamber://auto' })
 fireEvent.change(screen.getByPlaceholderText('e.g. rtsp://192.168.1.50/live'), { target: { value: 'rtsp://192.0.2.2/live' } })
 fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
 expect(submit.mock.calls[0][0].camera_url).toBe('rtsp://192.0.2.2/live')
})

it('allows both bed-size inputs to shrink in a narrow row', () => {
  modal()
  for (const axis of ['X mm', 'Y mm']) {
    expect(screen.getByPlaceholderText(axis)).toHaveClass('min-w-0')
  }
})

it('explains the farm default on the empty bed-clear field', () => {
  const props = { isOpen: true, onClose: vi.fn(), onSubmit: vi.fn() }
  const view = render(<PrinterModal {...props} defaultBedClear={0} />)
  const input = screen.getByRole('spinbutton', { name: 'Bed-clear time (minutes)' })
  expect(input).toHaveValue(null)
  expect(input).toHaveAttribute('placeholder', '0')
  expect(input).toHaveAccessibleDescription('Leave empty to use the farm default (0 minutes).')

  view.rerender(<PrinterModal {...props} defaultBedClear={null} />)
  expect(input).toHaveAttribute('placeholder', 'Farm default')
  expect(input).toHaveAccessibleDescription('Leave empty to use the farm default.')
})

it.each([['', null], ['0', 0], ['120', 120]])('saves the bed-clear setting %s', (value, expected) => {
  const submit = vi.fn()
  render(<PrinterModal isOpen defaultBedClear={17} onClose={vi.fn()} onSubmit={submit}
    printer={{ ...printer, bed_clear_minutes: 20 }} />)
  const input = screen.getByRole('spinbutton', { name: 'Bed-clear time (minutes)' })
  expect(input).toHaveValue(20)
  expect(input).toHaveAttribute('placeholder', '17')
  fireEvent.change(input, { target: { value } })
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
  expect(submit).toHaveBeenCalledWith(expect.objectContaining({ bed_clear_minutes: expected }), 199)
})

it.each([undefined, true])('saves the automatic plate wait setting from %s', initial => {
  const submit = modal({ wait_for_plate_clear: initial })
  const input = screen.getByRole('checkbox', { name: 'Wait for plate cleared before the next job' })
  expect(input).toHaveProperty('checked', Boolean(initial))
  expect(input).toHaveAccessibleDescription('After a print finishes, automatic dispatch waits until someone confirms the plate is cleared.')
  fireEvent.click(input)
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
  expect(submit).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ wait_for_plate_clear: !initial }), 199)
})
