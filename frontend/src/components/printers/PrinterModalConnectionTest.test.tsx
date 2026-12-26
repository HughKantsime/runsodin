import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import PrinterModal, { KNOWN_PRINTER_BEDS } from './PrinterModal'
import coverage from '../../utils/bambuModels.json'
import { PRINTER_TYPE_OPTIONS } from '../../utils/supportLevels'
import { DUAL_NOZZLE_MODELS, DUAL_NOZZLE_NAMES, connectionFailureMessage, dualNozzleModelName, isDualNozzle, isH3C } from '../../utils/shared'

const api = vi.hoisted(() => ({ testConnection: vi.fn() }))
vi.mock('../../api', () => ({ printers: api, getPlugConfig: vi.fn().mockResolvedValue(null) }))
vi.mock('../../permissions', () => ({ canDo: () => true, getCurrentUser: () => null }))
afterEach(() => { cleanup(); vi.clearAllMocks() })

const HOST = '192.0.2.77'
const SERIAL = 'FIXTURE-SERIAL-77'
const CODE = 'fixture-code-77'
const saved = { id: 199, name: 'shelf-1', model: 'P1S', slot_count: 4, api_type: 'bambu', api_host: HOST, api_key: `${SERIAL}|${CODE}` }

function fillNewBambu(submit = vi.fn()) {
  render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={submit} />)
  fireEvent.change(screen.getByRole('option', { name: /Bambu/ }).closest('select')!, { target: { value: 'bambu' } })
  fireEvent.change(screen.getByPlaceholderText('e.g., p1s-01, x1c-floor2'), { target: { value: 'shelf-1' } })
  fireEvent.change(screen.getByPlaceholderText('e.g., 192.168.1.100'), { target: { value: HOST } })
  fireEvent.change(screen.getByPlaceholderText('e.g., 00M09A380700000'), { target: { value: SERIAL } })
  fireEvent.change(screen.getByPlaceholderText('e.g., 12345678'), { target: { value: CODE } })
  return submit
}
const test = () => fireEvent.click(screen.getByRole('button', { name: 'Test Connection' }))
const failure = async () => { const message = await screen.findByTestId('connection-test-message'); await waitFor(() => expect(message.className).toMatch(/text-red-400/)); return message }

it.each([
  ['unreachable', /^ODIN could not reach a printer at that address\. Check that the printer is on/],
  ['auth', /^The printer answered but did not accept the credentials\. Re-enter the access code/],
  ['not_this_type', /^Something answered at that address, but not as the printer type you chose\. Check the printer type/],
  ['blocked_address', /^ODIN does not connect to that address\. Enter the printer's own address/],
  ['control_disabled', /^The printer answered, but it is not accepting control from ODIN\. Turn on LAN Only mode and Developer Mode/],
])('reason %s shows one sentence and one thing to do, without the address or credentials', async (reason, sentence) => {
  api.testConnection.mockResolvedValue({ success: false, error: 'Failed to connect. Check IP, serial, and access code.', reason })
  fillNewBambu()
  test()
  const message = await failure()
  expect(message).toHaveTextContent(sentence)
  expect(message.textContent).not.toContain(HOST)
  expect(message.textContent).not.toContain(SERIAL)
  expect(message.textContent).not.toContain(CODE)
  expect(message.textContent).not.toContain('Failed to connect')
})

it('asks for the new OctoPrint key here in Add Printer and under Edit Printer on the detail page', async () => {
  api.testConnection.mockResolvedValueOnce({ success: false, reason: 'auth' })
  render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={vi.fn()} />)
  fireEvent.change(screen.getByRole('option', { name: /OctoPrint/ }).closest('select')!, { target: { value: 'octoprint' } })
  fireEvent.change(screen.getByPlaceholderText('e.g., 192.168.1.100'), { target: { value: HOST } })
  fireEvent.change(screen.getByPlaceholderText('OctoPrint application key'), { target: { value: CODE } })
  test()
  expect(await failure()).toHaveTextContent('Create a new application key in OctoPrint (Settings, Application Keys) and paste it here.')
  expect(connectionFailureMessage('auth', 'octoprint', null, undefined, 'detail')).toContain('then enter it under Edit Printer.')
})

it.each(['unknown', undefined])('reason %s keeps the server sentence and the checklist', async reason => {
  api.testConnection.mockResolvedValue({ success: false, error: 'Failed to connect. Check IP, serial, and access code.', reason })
  fillNewBambu()
  test()
  expect(await failure()).toHaveTextContent(/^Failed to connect\. Check IP, serial, and access code\. Check that ODIN and the printer are on the same network/)
})

it('asks "Save anyway?" for a new printer whose connection was never tested', () => {
  const submit = fillNewBambu()
  fireEvent.click(screen.getByRole('button', { name: 'Add Printer' }))
  expect(submit).not.toHaveBeenCalled()
  expect(screen.getByTestId('save-anyway-prompt')).toHaveTextContent('The connection has not been tested with these details. Save anyway?')
  fireEvent.click(screen.getByRole('button', { name: 'Go back' }))
  expect(screen.queryByTestId('save-anyway-prompt')).toBeNull()
  expect(submit).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: 'Add Printer' }))
  fireEvent.click(screen.getByRole('button', { name: 'Save anyway' }))
  expect(submit).toHaveBeenCalledTimes(1)
  expect(submit.mock.calls[0][0]).toMatchObject({ api_type: 'bambu', api_host: HOST })
})

it('asks "Save anyway?" after a failed test, and says the test failed', async () => {
  api.testConnection.mockResolvedValue({ success: false, error: 'x', reason: 'auth' })
  const submit = fillNewBambu()
  test()
  await failure()
  fireEvent.click(screen.getByRole('button', { name: 'Add Printer' }))
  expect(submit).not.toHaveBeenCalled()
  expect(screen.getByTestId('save-anyway-prompt')).toHaveTextContent(/^The last connection test failed.*Save anyway\?$/)
  fireEvent.click(screen.getByRole('button', { name: 'Save anyway' }))
  expect(submit).toHaveBeenCalledTimes(1)
})

it('saves without asking after a passing test, and asks again once the tested details change', async () => {
  api.testConnection.mockResolvedValue({ success: true, state: 'idle', bed_temp: 0, ams_slots: 4 })
  const submit = fillNewBambu()
  test()
  await screen.findByText(/^Connected!/)
  fireEvent.change(screen.getByPlaceholderText('e.g., 192.168.1.100'), { target: { value: '192.0.2.78' } })
  fireEvent.click(screen.getByRole('button', { name: 'Add Printer' }))
  expect(submit).not.toHaveBeenCalled()
  expect(screen.getByTestId('save-anyway-prompt')).toBeInTheDocument()
  fireEvent.change(screen.getByPlaceholderText('e.g., 192.168.1.100'), { target: { value: HOST } })
  expect(screen.queryByTestId('save-anyway-prompt')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Add Printer' }))
  expect(submit).toHaveBeenCalledTimes(1)
})

it('editing a saved printer asks only when its connection details changed or its test failed', async () => {
  const submit = vi.fn()
  render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={submit} printer={saved} />)
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
  expect(submit).toHaveBeenCalledTimes(1) // unchanged connection: no question
  fireEvent.change(screen.getByPlaceholderText('e.g., 192.168.1.100'), { target: { value: '192.0.2.78' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
  expect(submit).toHaveBeenCalledTimes(1)
  expect(screen.getByTestId('save-anyway-prompt')).toBeInTheDocument()
  fireEvent.change(screen.getByPlaceholderText('e.g., 192.168.1.100'), { target: { value: HOST } })
  api.testConnection.mockResolvedValue({ success: false, error: 'x', reason: 'unreachable' })
  test()
  await failure()
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
  expect(submit).toHaveBeenCalledTimes(1)
  expect(screen.getByTestId('save-anyway-prompt')).toHaveTextContent(/last connection test failed/)
})

it.each([4, 8, 0, 5, 9])('shows both tray counts and submits the standard count when the printer reports %i', async standard => {
  const submit = fillNewBambu()
  const slots = screen.getByRole('option', { name: '12 slots (3x AMS)' }).closest('select')!
  expect(Array.from(slots.options, o => Number(o.value))).toEqual([1, 4, 8, 12, 16])
  if (![4, 8].includes(standard)) fireEvent.change(slots, { target: { value: '12' } })
  api.testConnection.mockResolvedValue({ success: true, state: 'idle', bed_temp: 0, ams_slots: standard, ams_ht_slots: 1 })
  test()
  expect(await screen.findByText(/^Connected!/)).toHaveTextContent(`${standard} AMS slots, 1 AMS HT`)
  fireEvent.click(screen.getByRole('button', { name: 'Add Printer' }))
  expect(submit.mock.calls[0][0].slot_count).toBe([4, 8].includes(standard) ? standard : 12)
})

it('renames a printer with no stored bed and submits only the bed axis the owner later edits', () => {
  const submit = vi.fn()
  render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={submit} printer={{ ...saved, model: 'H2D', bed_x_mm: null, bed_y_mm: null }} />)
  fireEvent.change(screen.getByPlaceholderText('e.g., p1s-01, x1c-floor2'), { target: { value: 'Renamed' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
  expect(submit.mock.calls[0][0].name).toBe('Renamed')
  expect(submit.mock.calls[0][0]).not.toHaveProperty('bed_x_mm')
  expect(submit.mock.calls[0][0]).not.toHaveProperty('bed_y_mm')
  fireEvent.change(screen.getByPlaceholderText('X mm'), { target: { value: '315' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
  expect(submit.mock.calls[1][0].bed_x_mm).toBe(315)
  expect(submit.mock.calls[1][0]).not.toHaveProperty('bed_y_mm')
})

it('retesting a saved printer leaves its slot count for Sync AMS to repair safely', async () => {
  const submit = vi.fn()
  render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={submit} printer={{ ...saved, slot_count: 5 }} />)
  expect(screen.getByRole('option', { name: '5 slots (current)' }).closest('select')).toHaveValue('5')
  api.testConnection.mockResolvedValue({ success: true, state: 'idle', bed_temp: 0, ams_slots: 4, ams_ht_slots: 1 })
  test()
  expect(await screen.findByText(/^Connected!/)).toHaveTextContent('4 AMS slots, 1 AMS HT')
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
  expect(submit.mock.calls[0][0]).not.toHaveProperty('slot_count')
})

it('asks for a valid count when changing a legacy Bambu model', () => {
  const submit = vi.fn()
  render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={submit} printer={{ ...saved, slot_count: 5 }} />)
  fireEvent.change(screen.getByRole('option', { name: 'H2D' }).closest('select')!, { target: { value: 'H2D' } })
  const slots = screen.getByRole('option', { name: 'Choose a slot count' }).closest('select')!
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
  expect(submit).not.toHaveBeenCalled()
  fireEvent.change(slots, { target: { value: '8' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
  expect(submit.mock.calls[0][0].slot_count).toBe(8)
})

it('keeps the replacement count editable after overriding a detected legacy model', () => {
  const submit = vi.fn()
  render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={submit}
    printer={{ ...saved, slot_count: 5, last_seen: '2026-11-21T19:57:00Z' }} />)
  fireEvent.click(screen.getAllByRole('button', { name: 'Override' })[0])
  fireEvent.change(screen.getByRole('option', { name: 'H2D' }).closest('select')!, { target: { value: 'H2D' } })
  const slots = screen.getByRole('option', { name: 'Choose a slot count' }).closest('select')!
  fireEvent.change(slots, { target: { value: '8' } })
  expect(slots).toBeInTheDocument()
  expect(slots).toHaveValue('8')
  fireEvent.change(slots, { target: { value: '4' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
  expect(submit.mock.calls[0][0]).toMatchObject({ model: 'H2D', slot_count: 4 })
})

it('leaves a non-Bambu count outside the menu unchanged', () => {
  const submit = vi.fn()
  render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={submit} printer={{ ...saved, model: 'Custom', api_type: 'moonraker', slot_count: 3 }} />)
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
  expect(submit.mock.calls[0][0]).not.toHaveProperty('slot_count')
})

it('creates a Prusa MK4 with its suggested 250 by 210 mm bed', async () => {
  const submit = vi.fn()
  api.testConnection.mockResolvedValue({ success: true })
  render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={submit} />)
  fireEvent.change(screen.getByRole('option', { name: /PrusaLink/ }).closest('select')!, { target: { value: 'prusalink' } })
  fireEvent.change(screen.getByPlaceholderText('e.g., p1s-01, x1c-floor2'), { target: { value: 'workshop-mk4' } })
  fireEvent.change(screen.getByPlaceholderText('e.g., Prusa MK4, Ender 3'), { target: { value: 'Prusa MK4' } })
  fireEvent.change(screen.getByPlaceholderText('e.g., 192.168.1.100'), { target: { value: HOST } })
  test()
  await screen.findByText(/^Connected!/)
  fireEvent.click(screen.getByRole('button', { name: 'Add Printer' }))
  expect(submit.mock.calls[0][0]).toMatchObject({ api_type: 'prusalink', model: 'Prusa MK4', bed_x_mm: 250, bed_y_mm: 210 })
})

it.each([[5, 4], [9, 4], [8, 8]])('switching to Bambu with %i slots submits %i', (initial, expected) => {
  const submit = fillNewBambu()
  const type = screen.getByRole('option', { name: /PrusaLink/ }).closest('select')!
  fireEvent.change(type, { target: { value: 'prusalink' } })
  const slots = screen.getByRole('option', { name: '8 slots (2x AMS)' }).closest('select')!
  fireEvent.change(slots, { target: { value: String(initial) } })
  fireEvent.change(type, { target: { value: 'bambu' } })
  fireEvent.click(screen.getByRole('button', { name: 'Add Printer' }))
  fireEvent.click(screen.getByRole('button', { name: 'Save anyway' }))
  expect(submit.mock.calls[0][0].slot_count).toBe(expected)
  expect(slots).toHaveValue(String(expected))
})

it('uses the seven P3C positions and bed for a synthetic N11-V2 probe', async () => {
  const submit = fillNewBambu()
  const menu = screen.getByRole('option', { name: 'A1 Mini' }).closest('select')!
  fireEvent.change(menu, { target: { value: 'A1 Mini' } })
  expect(screen.getByPlaceholderText('X mm')).toHaveValue(180)
  api.testConnection.mockResolvedValue({ success: true, model: 'N11-V2', ams_slots: 7 })
  test()
  expect(await screen.findByText(/^Connected!/)).toHaveTextContent('7 rack positions')
  expect(screen.getByText(/^Experimental · ODIN can monitor the P3C/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Add Printer' }))
  expect(submit.mock.calls[0][0]).toMatchObject({ model: 'P3C', slot_count: 7, bed_x_mm: 256, bed_y_mm: 256 })
})

it('offers H3C when adding a Bambu printer', () => {
  const submit = fillNewBambu()
  const select = screen.getByRole('option', { name: 'H3C' }).closest('select')!
  fireEvent.change(select, { target: { value: 'H3C' } })
  expect(select.value).toBe('H3C')
  expect(screen.getByText('9 rack positions')).toBeInTheDocument()
  expect(screen.queryByRole('option', { name: '1 slot (no AMS)' })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Add Printer' }))
  fireEvent.click(screen.getByRole('button', { name: 'Save anyway' }))
  expect(submit.mock.calls[0][0].slot_count).toBe(9)
})

it('keeps the nine H3C positions fixed when editing a previously configured printer', () => {
  render(<PrinterModal isOpen printer={{ ...saved, machine_type: 'Bambu Lab H3C', slot_count: 1,
    last_seen: '2026-11-21T19:57:00Z' }} onClose={vi.fn()} onSubmit={vi.fn()} />)
  expect(screen.getByText('9 rack positions')).toBeInTheDocument()
  expect(screen.getByRole('option', { name: '1 slot (current)' })).toBeInTheDocument()
  // The detected model still has its own Override button.
  expect(screen.getAllByRole('button', { name: 'Override' })).toHaveLength(1)
})

it('keeps a displayed rack model out of an unrelated edit', () => {
  const submit = vi.fn()
  render(<PrinterModal isOpen printer={{ ...saved, model: 'H3C', slot_count: 9, last_seen: '2026-11-21T19:57:00Z' }}
    onClose={vi.fn()} onSubmit={submit} />)
  fireEvent.change(screen.getByPlaceholderText('e.g., p1s-01, x1c-floor2'), { target: { value: 'Renamed' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
  expect(submit.mock.calls[0][0].name).toBe('Renamed')
  expect(submit.mock.calls[0][0]).not.toHaveProperty('model')
})

it('tests and saves an Experimental CC2 with a serial number and an optional code', async () => {
  const submit = vi.fn()
  api.testConnection.mockResolvedValue({ success: true, model: 'Reported model', detail: 'Reported model, Firmware 02.01.00.00' })
  render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={submit} />)
  const option = screen.getByRole('option', { name: 'Elegoo Centauri Carbon 2 (Experimental)' })
  fireEvent.change(option.closest('select')!, { target: { value: 'elegoo_cc2' } })
  fireEvent.change(screen.getByPlaceholderText('e.g., p1s-01, x1c-floor2'), { target: { value: 'fixture' } })
  fireEvent.change(screen.getByPlaceholderText('e.g., 192.168.1.100'), { target: { value: HOST } })
  fireEvent.change(screen.getByLabelText('Serial number'), { target: { value: SERIAL } })
  expect(screen.getByLabelText('Access code (optional)')).toHaveAttribute('type', 'password')
  test()
  expect(await screen.findByText(/Connected! Reported model, Firmware/)).toBeInTheDocument()
  expect(api.testConnection).toHaveBeenCalledWith(expect.objectContaining({ api_type: 'elegoo_cc2', api_host: HOST, serial: SERIAL, access_code: '' }))
  fireEvent.click(screen.getByRole('button', { name: 'Add Printer' }))
  expect(submit.mock.calls[0][0]).toMatchObject({ api_type: 'elegoo_cc2', api_key: SERIAL + '|', model: 'Reported model' })
})

it('keeps both dual-nozzle maps aligned with all identified models and firmware codes', () => {
  const names = Object.fromEntries(coverage.filter(row => row.dual).flatMap(({ model, code }) =>
    [[model.toUpperCase(), model], [code, model]]))
  expect(DUAL_NOZZLE_MODELS).toEqual(new Set(Object.keys(names)))
  expect(DUAL_NOZZLE_NAMES).toEqual(names)
  expect(DUAL_NOZZLE_MODELS).toEqual(new Set(['H2D', 'H2D PRO', 'H2C', 'O1D', 'O1E', 'O1C2']))
  for (const { model, code, dual } of coverage) {
    for (const spelling of [model, code, 'Bambu Lab ' + model]) {
      expect(isDualNozzle(spelling)).toBe(dual)
      expect(dualNozzleModelName(spelling)).toBe(dual ? model : spelling)
      expect(isH3C({ machine_type: spelling })).toBe(model === 'H3C')
    }
  }
})

const nonBambuCameraHint = 'Enter an rtsp:// or rtsps:// address, or use http:// or https:// for an MJPEG stream. Leave the username and password out of HTTP addresses.'
// backend/modules/printers/camera_urls.py: camera_url_for_storage allows HTTP(S)
// only for non-Bambu types. matches_protocol_target trims and lowercases the type.
const cameraSchemes = {
  bambu: ['rtsp://', 'rtsps://'],
  other: ['http://', 'https://', 'rtsp://', 'rtsps://'],
}

function expectCameraSchemes(expected: string[]) {
  const section = screen.getByPlaceholderText('e.g. rtsp://192.168.1.50/live').parentElement!
  const hint = within(section).getByText(/:\/\//)
  expect(hint.textContent?.match(/[a-z][a-z0-9+.-]*:\/\//gi)?.sort()).toEqual(expected)
}

const cameraDialogs = ['', ...PRINTER_TYPE_OPTIONS.map(option => option.value)].flatMap(protocol =>
  ['Add', 'Edit'].map(dialog => ({ protocol, dialog })),
)

it.each(cameraDialogs)('shows the accepted camera addresses in $dialog Printer for "$protocol"', ({ protocol, dialog }) => {
  const printer = dialog === 'Edit' ? { ...saved, api_type: protocol } : undefined
  render(<PrinterModal isOpen printer={printer} onClose={vi.fn()} onSubmit={vi.fn()} />)
  if (!printer) {
    const menu = screen.getByRole('option', { name: 'Manual (no connection)' }).closest('select')!
    fireEvent.change(menu, { target: { value: protocol } })
  }
  expectCameraSchemes(protocol === 'bambu' ? cameraSchemes.bambu : cameraSchemes.other)
  if (protocol !== 'bambu') expect(screen.getByText(nonBambuCameraHint)).toBeInTheDocument()
})

it('shows the accepted camera addresses for a saved legacy Bambu type', () => {
  render(<PrinterModal isOpen printer={{ ...saved, api_type: ' Bambu ' }} onClose={vi.fn()} onSubmit={vi.fn()} />)
  expectCameraSchemes(cameraSchemes.bambu)
})

it('sends the selected manual connection when replacing a Bambu camera with an HTTP camera', () => {
  const submit = vi.fn()
  render(<PrinterModal isOpen printer={saved} onClose={vi.fn()} onSubmit={submit} />)
  const menu = screen.getByRole('option', { name: 'Manual (no connection)' }).closest('select')!
  fireEvent.change(menu, { target: { value: '' } })
  const url = 'http://192.0.2.80/webcam/?action=stream'
  fireEvent.change(screen.getByPlaceholderText('e.g. rtsp://192.168.1.50/live'), { target: { value: url } })
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
  expect(submit.mock.calls[0][0]).toMatchObject({ api_type: null, camera_url: url })
})

it.each([
  { edit: undefined, expectedX: 180 },
  { edit: '310', expectedX: 310 },
  { edit: '', expectedX: null },
])('refreshes automatic bed dimensions after a model change with X override $edit', ({ edit, expectedX }) => {
  const submit = fillNewBambu()
  const menu = screen.getByRole('option', { name: 'H3C' }).closest('select')!
  fireEvent.change(menu, { target: { value: 'H3C' } })
  const x = screen.getByPlaceholderText('X mm')
  expect(x).toHaveValue(330)
  if (edit !== undefined) fireEvent.change(x, { target: { value: edit } })
  fireEvent.change(menu, { target: { value: 'A1 Mini' } })
  expect(x).toHaveValue(expectedX)
  expect(screen.getByPlaceholderText('Y mm')).toHaveValue(180)
  fireEvent.click(screen.getByRole('button', { name: 'Add Printer' }))
  fireEvent.click(screen.getByRole('button', { name: 'Save anyway' }))
  const payload = submit.mock.calls[0][0]
  expect(payload.bed_x_mm ?? null).toBe(expectedX)
  expect(payload.bed_y_mm).toBe(180)
})

it.each(coverage)('matches the declared Add Printer options and defaults for $model', row => {
  fillNewBambu()
  const menu = screen.getByRole('option', { name: 'Will auto-detect on first connect' }).closest('select')!
  expect(Array.from(menu.options).slice(1).map(option => option.value)).toEqual(coverage.map(item => item.model))
  fireEvent.change(menu, { target: { value: row.model } })
  expect(screen.getByPlaceholderText('X mm')).toHaveValue(row.bed?.[0] ?? null)
  expect(screen.getByPlaceholderText('Y mm')).toHaveValue(row.bed?.[1] ?? null)
  expect(Boolean(screen.queryByText(`${row.slots} rack positions`))).toBe(row.rack)
  const hints = {
    chamber: /Leave blank to auto-detect the built-in camera on P1P/,
    automatic: 'Leave blank to use the printer’s built-in camera. For a separate camera, enter its rtsp:// or rtsps:// address.',
    manual: 'To use a camera, enter its rtsp:// or rtsps:// address.',
  }
  expect(screen.getByText(hints[row.hint as keyof typeof hints])).toBeInTheDocument()
  expectCameraSchemes(cameraSchemes.bambu)
})

it('pins the Bambu menu and model defaults independently of the declaration', () => {
  expect(coverage.map(({ model, code, label, slots, bed, hint, dual, rack }) =>
    [model, code, label, slots, bed, hint, dual, rack])).toEqual([
    ['X1C', 'BL-P001', 'X1 Carbon', 4, [256, 256], 'automatic', false, false],
    ['X1E', 'C13', 'X1E', 4, [256, 256], 'automatic', false, false],
    ['X1', 'BL-P002', 'X1', 4, [256, 256], 'manual', false, false],
    ['P1S', 'C12', 'P1S', 4, [256, 256], 'chamber', false, false],
    ['P1P', 'C11', 'P1P', 1, [256, 256], 'chamber', false, false],
    ['P2S', 'N7', 'P2S', 4, [256, 256], 'automatic', false, false],
    ['A1', 'N2S', 'A1', 4, [256, 256], 'chamber', false, false],
    ['A1 Mini', 'N1', 'A1 Mini', 4, [180, 180], 'chamber', false, false],
    ['H2D', 'O1D', 'H2D', 4, [350, 320], 'automatic', true, false],
    ['H2D Pro', 'O1E', 'H2D Pro', 4, [350, 320], 'manual', true, false],
    ['H2S', 'O1S', 'H2S', 4, [340, 320], 'manual', false, false],
    ['H2C', 'O1C2', 'H2C', 4, [330, 320], 'manual', true, false],
    ['H3C', 'N10', 'H3C', 9, [330, 320], 'automatic', false, true],
    ['P3C', 'N11', 'P3C', 7, [256, 256], 'manual', false, true],
  ])
})

it('preserves the exact ordered bed aliases, including entries that overlap', () => {
  const bed = (model: string) => coverage.find(row => row.model === model)!.bed
  expect(Object.entries(KNOWN_PRINTER_BEDS)).toEqual([
    ['x1 carbon', bed('X1C')], ['x1c', bed('X1C')], ['x1e', bed('X1E')], ['x1', bed('X1')],
    ['p1s', bed('P1S')], ['p1p', bed('P1P')], ['a1 mini', bed('A1 Mini')], ['a1', bed('A1')],
    ['h2d pro', bed('H2D Pro')], ['h2d', bed('H2D')], ['h2s', bed('H2S')], ['h2c', bed('H2C')], ['h3c', bed('H3C')],
    ['p2s', bed('P2S')], ['p3c', bed('P3C')], ['mk4', [250, 210]], ['mk3', [250, 210]], ['mini', [180, 180]],
    ['ender 3', [220, 220]], ['ender-3', [220, 220]], ['voron', [300, 300]],
  ])
})

it.each([
  ['X1 Carbon Combo', 'Leave blank to use'], ['Bambu Lab H2D', 'To use a camera'],
  ['N10', 'Leave blank to use'], ['Bambu Lab A1-Mini', 'Leave blank to auto-detect'],
  ['P1S Plus', 'To use a camera'], ['H2D Prototype', 'To use a camera'],
])('matches camera setup to the stored model spelling %s', (model, hint) => {
  render(<PrinterModal isOpen printer={{ ...saved, model }} onClose={vi.fn()} onSubmit={vi.fn()} />)
  expect(screen.getByText(new RegExp('^' + hint))).toBeInTheDocument()
})

it.each(['N11', 'N11-V2', 'Bambu Lab P3C', '331SYNTHETIC'])('recognizes synthetic P3C identity %s', async value => {
  const { bambuSlotCounts } = await import('../../utils/shared')
  expect(bambuSlotCounts(value)).toEqual([7])
})

it('uses the synthetic serial even when the stored model disagrees', async () => {
  const { isP3C } = await import('../../utils/shared')
  expect(isP3C({ api_type: 'bambu', serial: '331SYNTHETIC', model: 'P1S' })).toBe(true)
  expect(isP3C({ api_type: 'moonraker', serial: '331SYNTHETIC' })).toBe(false)
})

it('replaces an inferred synthetic rack, preserves manual choices and follows a new probe', async () => {
  const submit = fillNewBambu()
  const menu = screen.getByRole('option', { name: 'P3C' }).closest('select')!
  const serial = screen.getByPlaceholderText('e.g., 00M09A380700000')
  fireEvent.change(menu, { target: { value: 'A1 Mini' } })
  fireEvent.change(serial, { target: { value: 'SYNTHETIC' } })
  expect(menu).toHaveValue('A1 Mini')
  fireEvent.change(serial, { target: { value: '331SYNTHETIC' } })
  expect(menu).toHaveValue('P3C')
  expect(screen.getByPlaceholderText('X mm')).toHaveValue(256)
  fireEvent.change(serial, { target: { value: 'SYNTHETIC2' } })
  expect(screen.queryByText('7 rack positions')).toBeNull()
  api.testConnection.mockResolvedValueOnce({ success: true, model: 'P3C', ams_slots: 7 })
  test()
  await screen.findByText(/^Connected! 7 rack positions/)
  api.testConnection.mockResolvedValueOnce({ success: true, model: 'H3C', ams_slots: 9 })
  fireEvent.click(screen.getByRole('button', { name: 'Connected' }))
  await screen.findByText(/^Connected! 9 rack positions/)
  expect(menu).toHaveValue('H3C')
  fireEvent.click(screen.getByRole('button', { name: 'Add Printer' }))
  expect(submit.mock.calls[0][0]).toMatchObject({ model: 'H3C', slot_count: 9, bed_x_mm: 330, bed_y_mm: 320 })
})

it('replaces the saved synthetic P3C bed and count when a probe identifies a fixed printer', async () => {
  const submit = vi.fn()
  render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={submit}
    printer={{ ...saved, model: 'P3C', machine_type: 'N11', slot_count: 7, bed_x_mm: 256, bed_y_mm: 256 }} />)
  api.testConnection.mockResolvedValueOnce({ success: true, model: 'A1 Mini', ams_slots: 4 })
  test()
  await screen.findByText(/^Connected!/)
  expect(screen.queryByText(/monitor the P3C/)).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
  expect(submit.mock.calls[0][0]).toMatchObject({ model: 'A1 Mini', slot_count: 4, bed_x_mm: 180, bed_y_mm: 180 })
})

it.each([true, false])('sends the confirmed replacement model with manual selection %s', async manual => {
  const submit = vi.fn()
  render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={submit}
    printer={{ ...saved, model: 'P3C', machine_type: 'N11', slot_count: 7 }} />)
  if (manual) fireEvent.change(screen.getByRole('option', { name: 'A1 Mini' }).closest('select')!, { target: { value: 'A1 Mini' } })
  api.testConnection.mockResolvedValueOnce({ success: true, model: 'A1 Mini', ams_slots: 4 })
  test()
  await screen.findByText(/^Connected!/)
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
  expect(submit.mock.calls[0][0]).toMatchObject({ model: 'A1 Mini', machine_type: 'A1 Mini', slot_count: 4 })
})

it('does not submit an unconfirmed machine type after changing the tested model', async () => {
  const submit = vi.fn()
  render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={submit} printer={saved} />)
  api.testConnection.mockResolvedValueOnce({ success: true, model: 'A1 Mini' })
  test()
  await screen.findByText(/^Connected!/)
  fireEvent.change(screen.getByRole('option', { name: 'A1' }).closest('select')!, { target: { value: 'A1' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
  expect(submit.mock.calls[0][0]).not.toHaveProperty('machine_type')
})

it.each([false, true])('keeps a typed width and restores the chosen count after a temporary P3C serial %s', async changeSerial => {
  const submit = fillNewBambu()
  const serial = screen.getByPlaceholderText('e.g., 00M09A380700000')
  const width = screen.getByPlaceholderText('X mm')
  fireEvent.change(width, { target: { value: '173' } })
  fireEvent.change(screen.getByRole('option', { name: '8 slots (2x AMS)' }).closest('select')!, { target: { value: '8' } })
  if (changeSerial) {
    fireEvent.change(serial, { target: { value: '331SYNTHETIC' } })
    expect(width).toHaveValue(173)
    fireEvent.change(serial, { target: { value: SERIAL } })
  }
  api.testConnection.mockResolvedValueOnce({ success: true, model: 'A1 Mini', ams_slots: 4 })
  test()
  await screen.findByText(/^Connected!/)
  fireEvent.click(screen.getByRole('button', { name: 'Add Printer' }))
  expect(submit.mock.calls[0][0]).toMatchObject({ bed_x_mm: 173, bed_y_mm: 180, slot_count: changeSerial ? 8 : 4 })
})

it('restores the saved bed and slots when returning to the original serial', () => {
  const submit = vi.fn()
  render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={submit}
    printer={{ ...saved, bed_x_mm: 245, bed_y_mm: 249, slot_count: 8 }} />)
  const serial = screen.getByPlaceholderText('e.g., 00M09A380700000')
  fireEvent.change(serial, { target: { value: '331SYNTHETIC' } })
  expect(screen.getByPlaceholderText('X mm')).toHaveValue(256)
  expect(screen.getByText('7 rack positions')).toBeInTheDocument()
  fireEvent.change(serial, { target: { value: SERIAL } })
  expect(screen.getByPlaceholderText('X mm')).toHaveValue(245)
  expect(screen.getByPlaceholderText('Y mm')).toHaveValue(249)
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
  for (const field of ['model', 'bed_x_mm', 'bed_y_mm', 'slot_count']) expect(submit.mock.calls[0][0]).not.toHaveProperty(field)
})

it('leaves a saved bed and count alone when the saved serial identifies a P3C', () => {
  const submit = vi.fn()
  render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={submit}
    printer={{ ...saved, api_key: `331SYNTHETIC|${CODE}`, bed_x_mm: 238, bed_y_mm: 244, slot_count: 7 }} />)
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
  for (const field of ['bed_x_mm', 'bed_y_mm', 'slot_count']) expect(submit.mock.calls[0][0]).not.toHaveProperty(field)
})

it('does not submit a machine type confirmed at a different address', async () => {
  const submit = vi.fn()
  render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={submit} printer={{ ...saved, machine_type: 'C12' }} />)
  api.testConnection.mockResolvedValueOnce({ success: true, model: 'A1 Mini' })
  test()
  await screen.findByText(/^Connected!/)
  fireEvent.change(screen.getByPlaceholderText('e.g., 192.168.1.100'), { target: { value: '192.0.2.78' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
  fireEvent.click(screen.getByRole('button', { name: 'Save anyway' }))
  expect(submit.mock.calls[0][0]).not.toHaveProperty('machine_type')
})

it.each([
  ['moonraker', 'Voron 2.4', 'Voron 2.4 R2', 300, 1],
  ['moonraker', 'Voron 2.4', 'Custom build', 300, 1],
  ['bambu', 'P1S', 'X1C', 245, 8],
] as const)('BASE keeps the saved bed and slots when editing %s model text', (api_type, model, replacement, size, slot_count) => {
  const submit = vi.fn()
  render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={submit}
    printer={{ ...saved, api_type, model, slot_count, bed_x_mm: size, bed_y_mm: size }} />)
  const field = api_type === 'bambu' ? screen.getByRole('option', { name: replacement }).closest('select')!
    : screen.getByPlaceholderText('e.g., Prusa MK4, Ender 3')
  fireEvent.change(field, { target: { value: replacement } })
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
  const payload = submit.mock.calls[0][0]
  expect(payload.model).toBe(replacement)
  for (const key of ['slot_count', 'bed_x_mm', 'bed_y_mm', 'machine_type']) expect.soft(payload).not.toHaveProperty(key)
  expect(screen.getByPlaceholderText('X mm')).toHaveValue(size)
  expect(screen.getByPlaceholderText('Y mm')).toHaveValue(size)
})

it.each(['P1S', 'H3C'])('BASE keeps the chosen %s when a connection test names another ordinary model', async model => {
  const submit = fillNewBambu()
  const menu = screen.getByRole('option', { name: model }).closest('select')!
  fireEvent.change(menu, { target: { value: model } })
  api.testConnection.mockResolvedValueOnce({ success: true, model: 'A1 Mini', ams_slots: 8 })
  test()
  await screen.findByText(/^Connected!/)
  fireEvent.click(screen.getByRole('button', { name: 'Add Printer' }))
  expect(submit.mock.calls[0][0]).toMatchObject({ model, slot_count: model === 'H3C' ? 9 : 8 })
})

it('keeps a manually chosen P3C while the operator enters an unrecognized serial', () => {
  fillNewBambu()
  const menu = screen.getByRole('option', { name: 'P3C' }).closest('select')!
  fireEvent.change(menu, { target: { value: 'P3C' } })
  fireEvent.change(screen.getByPlaceholderText('e.g., 00M09A380700000'), { target: { value: 'SYNTHETIC' } })
  expect(menu).toHaveValue('P3C')
  expect(screen.getByText('7 rack positions')).toBeInTheDocument()
})

it('BASE keeps the selected count and bed on a saved printer after testing a different ordinary model', async () => {
  const submit = vi.fn()
  render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={submit}
    printer={{ ...saved, bed_x_mm: 245, bed_y_mm: 249, slot_count: 8 }} />)
  const menu = screen.getByRole('option', { name: 'X1C' }).closest('select')!
  fireEvent.change(menu, { target: { value: 'X1C' } })
  api.testConnection.mockResolvedValueOnce({ success: true, model: 'X1C', ams_slots: 4 })
  test()
  await screen.findByText(/^Connected!/)
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
  expect(submit.mock.calls[0][0].model).toBe('X1C')
  for (const key of ['machine_type', 'slot_count', 'bed_x_mm', 'bed_y_mm']) expect(submit.mock.calls[0][0]).not.toHaveProperty(key)
})
