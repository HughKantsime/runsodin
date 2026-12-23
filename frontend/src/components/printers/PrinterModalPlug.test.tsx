import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import PrinterModal from './PrinterModal'

const fetchAPI = vi.hoisted(() => vi.fn())
vi.mock('../../api/client', () => ({ fetchAPI }))
vi.mock('../../api', () => import('../../api/printers'))
// Not a platform superadmin, so the MQTT hint is plain text and loads nothing.
vi.mock('../../permissions', () => ({ canDo: () => true, getCurrentUser: () => ({ role: 'operator', group_id: 1 }) }))

const printer = { id: 199, name: 'Fixture', model: 'P1S', slot_count: 4, api_type: 'bambu' }
const saved = { configured: true, type: 'tasmota', host: '192.0.2.10', auto_on: false, auto_off: true, cooldown_minutes: 0 }
const save = () => fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))
const testButton = () => screen.getByRole('button', { name: 'Test' })
const plugType = () => screen.getByRole('option', { name: 'MQTT Plug' }).closest('select')!
const delay = () => screen.getByRole('spinbutton', { name: /Wait before switching off/ })
const change = (input: HTMLElement, value: string) => fireEvent.change(input, { target: { value } })

async function edit(overrides = {}) {
  fetchAPI.mockResolvedValueOnce({ ...saved, ...overrides })
  const submit = vi.fn()
  await act(async () => { render(<PrinterModal isOpen printer={printer} onClose={vi.fn()} onSubmit={submit} />) })
  expect(fetchAPI).toHaveBeenCalledWith('/printers/199/plug')
  return submit
}

afterEach(() => {
  cleanup()
  fetchAPI.mockReset()
  delete document.documentElement.dataset.themeFamily
})

it.each(['classic', 'foundry'])('shows stored switches and zero in %s without changing them on save', async family => {
  document.documentElement.dataset.themeFamily = family
  const submit = await edit()
  expect(screen.getByRole('switch', { name: 'Switch on before a print' })).not.toBeChecked()
  expect(screen.getByRole('switch', { name: 'Switch off after a print' })).toBeChecked()
  expect(delay()).toHaveValue(0)
  expect(delay()).toHaveAccessibleDescription(/0/)
  if (family === 'classic') {
    expect(screen.getByRole('dialog').querySelector('[data-foundry-ui]')).toBeNull()
    expect(delay()).toHaveClass('rounded-md', 'bg-[var(--brand-card-bg)]')
  } else expect(delay().closest('[data-foundry-ui="modal"]')).toBeTruthy()
  save()
  expect(submit.mock.calls[0][0]).not.toHaveProperty('plug')
})

it('keeps the disabled delay and submits only changed switches', async () => {
  const submit = await edit({ auto_off: false, cooldown_minutes: 19 })
  expect(delay()).toBeDisabled()
  expect(delay()).toHaveValue(19)
  for (const control of screen.getAllByRole('switch')) fireEvent.click(control)
  expect(delay()).toBeEnabled()
  save()
  expect(submit.mock.calls[0][0].plug).toEqual({ auto_off: true, auto_on: true })
})

it.each(['15', '0', '1440', '-1', '1441', '1.5', ''])('saves only valid edited waits when switching auto-off off (%s)', async value => {
  const submit = await edit({ cooldown_minutes: 5 })
  change(delay(), value)
  fireEvent.click(screen.getByRole('switch', { name: 'Switch off after a print' }))
  expect(delay()).toBeDisabled()
  save()
  expect(submit.mock.calls[0][0].plug).toEqual(['15', '0', '1440'].includes(value)
    ? { auto_off: false, cooldown_minutes: Number(value) } : { auto_off: false })
})

it.each(['success', 'failure'])('locks the plug controls until loading ends in %s', async outcome => {
  let finish!: () => void
  fetchAPI.mockReturnValueOnce(new Promise((resolve, reject) => {
    finish = () => outcome === 'success' ? resolve(saved) : reject(new Error('offline'))
  }))
  render(<PrinterModal isOpen printer={printer} onClose={vi.fn()} onSubmit={vi.fn()} />)
  expect(plugType()).toBeDisabled()
  expect(plugType().closest('[aria-busy="true"]')).toBeTruthy()
  expect(screen.getByRole('button', { name: 'Save Changes' })).toBeEnabled()
  await act(async () => finish())
  expect(plugType()).toBeEnabled()
  expect(plugType().closest('[aria-busy="true"]')).toBeNull()
  if (outcome === 'failure') change(plugType(), 'tasmota')
  else expect(screen.getByDisplayValue(saved.host)).toBeEnabled()
  expect(delay()).toBeEnabled()
  expect(testButton()).toBeEnabled()
  for (const control of screen.getAllByRole('switch')) expect(control).toBeEnabled()
})

it.each(['-1', '1441', '1.5', ''])('rejects a delay of "%s" and saves a corrected delay alone', async value => {
  const submit = await edit()
  change(delay(), value)
  save()
  expect(submit).not.toHaveBeenCalled()
  expect(screen.getByRole('alert')).toHaveTextContent(/whole number.*0.*1440/)
  change(delay(), '1440')
  save()
  expect(submit.mock.calls[0][0].plug).toEqual({ cooldown_minutes: 1440 })
})

it('disables Test before the printer has an id and shows defaults only with a plug', () => {
  render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={vi.fn()} />)
  change(screen.getByRole('option', { name: /Bambu/ }).closest('select')!, 'bambu')
  expect(screen.queryByRole('switch')).toBeNull()
  change(screen.getByRole('option', { name: 'MQTT Plug' }).closest('select')!, 'mqtt')
  expect(delay()).toHaveValue(5)
  expect(testButton()).toBeDisabled()
  expect(testButton()).toHaveAccessibleDescription('Save the printer first to test its plug')
})

it('checks the typed settings once without submitting and clears the result on edit', async () => {
  const submit = await edit({ type: 'homeassistant', host: 'http://192.0.2.10', entity_id: 'switch.old' })
  const token = crypto.randomUUID()
  change(screen.getByDisplayValue('switch.old'), 'switch.new')
  change(screen.getByPlaceholderText('Long-lived access token'), token)
  let finish!: (value: unknown) => void
  fetchAPI.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
  const button = testButton()
  fireEvent.click(button)
  expect(button).toBeDisabled()
  expect(button).toHaveTextContent('Testing...')
  fireEvent.click(button)
  expect(fetchAPI).toHaveBeenCalledTimes(2)
  const [url, options] = fetchAPI.mock.calls[1]
  expect(url).toBe('/printers/199/plug/test')
  expect(options.method).toBe('POST')
  expect(JSON.parse(options.body)).toEqual({ type: 'homeassistant', host: 'http://192.0.2.10', entity_id: 'switch.new', auth_token: token })
  await act(async () => finish({ ok: true, power_state: 'off', reason: null }))
  expect(screen.getByRole('status')).toHaveTextContent('Plug answered: off')
  expect(submit).not.toHaveBeenCalled()
  change(screen.getByDisplayValue('switch.new'), 'switch.other')
  expect(screen.queryByText('Plug answered: off')).toBeNull()
  fetchAPI.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
  fireEvent.click(testButton())
  change(screen.getByDisplayValue('switch.other'), 'switch.latest')
  await act(async () => finish({ ok: true, power_state: 'on', reason: null }))
  expect(screen.getByRole('status')).toBeEmptyDOMElement()
  fetchAPI.mockRejectedValueOnce(new Error(token))
  await act(async () => fireEvent.click(testButton()))
  expect(screen.getByRole('status')).toHaveTextContent('Failed to test connection')
  expect(screen.getByRole('status')).not.toHaveTextContent(token)
  save()
  expect(submit.mock.calls[0][0].plug).toEqual({ entity_id: 'switch.latest', auth_token: token })
})

it.each([
  [null, 'on', 'Plug answered: on'],
  ['unreachable', null, 'ODIN could not reach the plug'],
  ['refused', null, 'Check the access token'],
  ['invalid', null, 'Check the plug settings: something is missing or not valid.'],
  ['blocked', null, 'Destination blocked by local policy'],
  ['bad_response', null, 'ODIN could not read the plug'],
  ['not_supported', null, 'ODIN cannot ask an MQTT plug for its state, and has not seen one yet.'],
  ['not_supported', 'off', 'ODIN cannot ask an MQTT plug for its state. The last state it saw: off.'],
  ['not_supported', 'on', 'ODIN cannot ask an MQTT plug for its state. The last state it saw: on.'],
])('announces %s / %s without sending a blank token', async (reason, power_state, message) => {
  await edit({ type: reason === 'not_supported' ? 'mqtt' : 'homeassistant', entity_id: 'switch.saved' })
  fetchAPI.mockResolvedValueOnce({ ok: !reason, power_state, reason })
  await act(async () => fireEvent.click(testButton()))
  expect(JSON.parse(fetchAPI.mock.calls[1][1].body)).not.toHaveProperty('auth_token')
  expect(screen.getByRole('status')).toHaveTextContent(message!)
})

it('offers an energy topic only for MQTT and saves it separately from the command', async () => {
  const submit = await edit()
  expect(screen.queryByLabelText('Energy topic (optional)')).toBeNull()
  change(plugType(), 'mqtt')
  const field = screen.getByLabelText('Energy topic (optional)')
  expect(field).toHaveAccessibleDescription(/at least once a minute/)
  expect(field).toHaveAttribute('maxlength', '255')
  change(field, '  tele/printer1/SENSOR ')
  save()
  expect(submit.mock.calls[0][0].plug).toMatchObject({ type: 'mqtt', energy_source: 'tele/printer1/SENSOR' })
  change(plugType(), 'homeassistant')
  expect(screen.queryByLabelText('Energy topic (optional)')).toBeNull()
})

it('omits a topic unchanged after trimming', async () => {
  const submit = await edit({ type: 'mqtt', entity_id: 'power', energy_source: 'meter' })
  change(screen.getByLabelText('Energy topic (optional)'), ' meter ')
  save()
  expect(submit.mock.calls[0][0]).not.toHaveProperty('plug')
})

it.each(['', '   '])('loads the saved meter and clears only that field with "%s"', async value => {
  const submit = await edit({ type: 'mqtt', entity_id: 'power', energy_source: 'meter' })
  const field = screen.getByLabelText('Energy topic (optional)')
  expect(field).toHaveValue('meter')
  change(field, value)
  save()
  expect(submit.mock.calls[0][0].plug).toEqual({ energy_source: null })
})
