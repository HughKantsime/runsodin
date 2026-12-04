import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import PrinterModal from './PrinterModal'

const access = vi.hoisted(() => ({ edit: true }))
vi.mock('../../permissions', () => ({ canDo: (action: string) => action === 'printers.edit' && access.edit, getCurrentUser: () => null }))
vi.mock('../../api', async () => ({
  printers: (await import('../../api/printers')).printers, getPlugConfig: async () => null,
}))
const saved = { id: 7, name: 'Klipper', api_type: 'moonraker', api_host: 'printer.test', slot_count: 1 }
const button = () => screen.getByRole('button', { name: 'Find camera again' })
const field = () => screen.getByPlaceholderText('e.g. rtsp://192.168.1.50/live')

afterEach(() => { cleanup(); access.edit = true; vi.unstubAllGlobals() })

const offPrinter = { ...saved, camera_enabled: false, org_write_allowed: true }
const offLine = 'Camera is off for this printer.'
const clearingWarning = 'Saving with this field empty turns the camera off for this printer.'

it.each([
  ['new printer', null, true],
  ['camera on', { ...offPrinter, camera_enabled: true }, true],
  ['no edit permission', offPrinter, false],
  ['read-only shared printer', { ...offPrinter, org_write_allowed: false }, true],
] as const)('hides camera recovery for %s', (_label, printer, edit) => {
  access.edit = edit
  render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={vi.fn()} printer={printer} />)
  expect(screen.queryByText(offLine)).toBeNull()
  expect(screen.queryByRole('button', { name: 'Turn camera on' })).toBeNull()
})

it.each([false, true])('requests enable once and refreshes when server state is %s', async initialState => {
  let enabled = initialState
  const fetch = vi.fn(async (_url, options) => {
    enabled = options.body ? JSON.parse(options.body).enabled : !enabled
    return Response.json({ camera_enabled: enabled })
  })
  vi.stubGlobal('fetch', fetch)
  const refresh = vi.fn()
  render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={vi.fn()} onCameraFound={refresh} printer={offPrinter} />)
  expect(screen.getByText(offLine)).toBeVisible()
  const enable = screen.getByRole('button', { name: 'Turn camera on' })
  fireEvent.click(enable)
  fireEvent.click(enable)
  expect(await screen.findByText('Camera is on.')).toBeVisible()
  expect(fetch).toHaveBeenCalledOnce()
  expect(fetch).toHaveBeenCalledWith('/api/cameras/7/toggle', expect.objectContaining({
    method: 'PATCH', body: JSON.stringify({ enabled: true }),
  }))
  expect(enabled).toBe(true)
  expect(refresh).toHaveBeenCalledOnce()
  expect(screen.queryByText(offLine)).toBeNull()
  expect(screen.queryByRole('button', { name: 'Turn camera on' })).toBeNull()
})

it('shows the clearing warning only while a saved camera address is empty', () => {
  const url = 'http://printer.test/live'
  render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={vi.fn()} printer={{ ...saved, camera_enabled: true, camera_url: url }} />)
  expect(screen.queryByText(clearingWarning)).toBeNull()
  fireEvent.change(field(), { target: { value: '' } })
  expect(screen.getByText(clearingWarning)).toBeVisible()
  fireEvent.change(field(), { target: { value: url } })
  expect(screen.queryByText(clearingWarning)).toBeNull()
})

it('does not warn about turning off a camera that is already off', () => {
  render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={vi.fn()} printer={{ ...offPrinter, camera_url: 'http://printer.test/live' }} />)
  fireEvent.change(field(), { target: { value: '' } })
  expect(screen.queryByText(clearingWarning)).toBeNull()
  expect(screen.getByText(offLine)).toBeVisible()
})

it.each([403, 404])('withdraws the button if the printer is no longer writable (%s)', async status => {
  const fetch = vi.fn().mockResolvedValue(Response.json({}, { status }))
  vi.stubGlobal('fetch', fetch)
  render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={vi.fn()} printer={offPrinter} />)
  fireEvent.click(screen.getByRole('button', { name: 'Turn camera on' }))
  expect(await screen.findByText('You do not have permission to change this camera.')).toBeVisible()
  expect(screen.queryByText(offLine)).toBeNull()
  expect(fetch).toHaveBeenCalledTimes(1)
})

it('shows the refused host and preserves the typed address', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json({ found: false, camera_enabled: false,
    camera_url: null, reason: 'not_same_host', pickup_reason: 'different_host', host: 'camera.test' })))
  render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={vi.fn()} printer={offPrinter} />)
  fireEvent.change(field(), { target: { value: 'http://manual.test/live' } })
  fireEvent.click(button())
  expect(await screen.findByText('The printer lists a camera on another address (camera.test). Enter the camera address by hand.')).toBeVisible()
  expect(field()).toHaveValue('http://manual.test/live')
  expect(screen.getByText(offLine)).toBeVisible()
})

it('explains an invalid listed camera address and preserves the typed address', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json({ found: false, camera_enabled: false,
    camera_url: null, reason: 'blocked_by_policy', pickup_reason: 'invalid' })))
  render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={vi.fn()} printer={offPrinter} />)
  fireEvent.change(field(), { target: { value: 'http://manual.test/live' } })
  fireEvent.click(button())
  expect(await screen.findByText('The printer lists a camera address O.D.I.N. cannot use. Enter the camera address by hand.')).toBeVisible()
  expect(field()).toHaveValue('http://manual.test/live')
})

it('removes the off line after rediscovery and warns before clearing the found address', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json({ found: true, camera_enabled: true,
    camera_url: 'http://printer.test/live', reason: null })))
  render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={vi.fn()} printer={offPrinter} />)
  fireEvent.click(button())
  await screen.findByText('Camera address updated.')
  expect(screen.queryByText(offLine)).toBeNull()
  fireEvent.change(field(), { target: { value: '' } })
  expect(screen.getByText(clearingWarning)).toBeVisible()
})

it.each(['new', 'different printer type', 'no edit permission'])('hides rediscovery for %s', scenario => {
  access.edit = scenario !== 'no edit permission'
  render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={vi.fn()}
    printer={scenario === 'new' ? null : { ...saved, api_type: scenario === 'different printer type' ? 'bambu' : 'moonraker' }} />)
  if (scenario === 'new') fireEvent.change(screen.getByRole('option', { name: /Klipper/ }).closest('select')!, { target: { value: 'moonraker' } })
  expect(screen.queryByRole('button', { name: 'Find camera again' })).toBeNull()
})

it.each([
  ['printer_unreachable', 'ODIN could not read the webcam list from this printer.'],
  ['no_webcam_listed', 'The printer has no webcams listed.'],
  ['no_mjpeg_webcam', 'The printer has no enabled MJPEG webcam.'],
  ['not_same_host', 'The camera is on another device, so enter its address in the camera field.'],
  ['no_answer', 'The camera did not return a usable stream.'],
  ['blocked_by_policy', 'ODIN’s network policy blocks this camera address.'],
])('explains %s and preserves the field', async (reason, sentence) => {
  const fetch = vi.fn().mockResolvedValue(Response.json({ found: false, camera_url: null, reason }))
  vi.stubGlobal('fetch', fetch)
  render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={vi.fn()} printer={{ ...saved, camera_url: 'rtsp://camera/typed' }} />)
  fireEvent.click(button())
  expect(await screen.findByText(sentence)).toBeVisible()
  expect(field()).toHaveValue('rtsp://camera/typed')
  expect(fetch).toHaveBeenCalledTimes(1)
  expect(fetch).toHaveBeenCalledWith('/api/printers/7/camera/rediscover', expect.objectContaining({ method: 'POST' }))
})

it('shows the saved masked address and sends only subsequent camera edits', async () => {
  const masked = 'http://printer.test/live?token=***'
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json({ found: true, camera_url: masked, reason: null })))
  const submit = vi.fn()
  render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={submit} printer={saved} />)
  fireEvent.click(button())
  await screen.findByText('Camera address updated.')
  expect(field()).toHaveValue(masked)
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
  expect(submit.mock.calls[0][0]).not.toHaveProperty('camera_url')
  fireEvent.change(field(), { target: { value: '' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
  expect(submit.mock.calls[1][0].camera_url).toBeNull()
})

it.each([
  'http://printer.test/live?token=***',
  'rtsp://***@printer.test/live',
  'rtsps://printer.test:7441/***',
])('omits the rediscovered address after reopening and renaming (%s)', async masked => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json({ found: true, camera_url: masked, reason: null })))
  const props = { onClose: vi.fn(), onSubmit: vi.fn() }
  const view = render(<PrinterModal {...props} isOpen printer={saved} />)
  fireEvent.click(button())
  await screen.findByText('Camera address updated.')
  const refreshed = { ...saved, camera_url: masked }
  view.rerender(<PrinterModal {...props} isOpen={false} printer={refreshed} />)
  view.rerender(<PrinterModal {...props} isOpen printer={refreshed} />)
  fireEvent.change(screen.getByDisplayValue('Klipper'), { target: { value: 'Renamed' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
  expect(props.onSubmit.mock.calls[0][0]).not.toHaveProperty('camera_url')
  fireEvent.change(field(), { target: { value: masked.replace('printer.test', 'other.test') } })
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
  expect(props.onSubmit).toHaveBeenCalledTimes(1)
})
