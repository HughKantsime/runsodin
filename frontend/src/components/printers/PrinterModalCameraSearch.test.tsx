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
