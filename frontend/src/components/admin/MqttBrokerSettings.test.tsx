import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import GeneralTab from './GeneralTab'
import PrinterModal from '../printers/PrinterModal'

const state = vi.hoisted(() => ({ user: { role: 'admin', group_id: null as number | null }, events: true }))
vi.mock('../../permissions', async original => ({ ...await original(), getCurrentUser: () => state.user }))
vi.mock('../../LicenseContext', () => ({ useLicense: () => ({
  isPro: state.events, hasFeature: (key: string) => state.events && key === 'mqtt_republish',
}) }))

const path = '/api/config/mqtt-republish'
const mask = '•'.repeat(8)
const config = { host: 'broker.test', port: 8883, username: 'operator', password: mask, topic_prefix: 'shop/', enabled: false, use_tls: true }
const request = vi.fn()
const reply = (body: unknown, status = 200) => Response.json(body, { status })
beforeEach(() => {
  state.user = { role: 'admin', group_id: null }
  state.events = true
  request.mockReset().mockImplementation(async () => reply(config))
  vi.stubGlobal('fetch', async (url: string, options: RequestInit) => {
    if (url.startsWith(path)) return request(url, options.method ?? 'GET', options.body && JSON.parse(String(options.body)))
    if (url.endsWith('/plug')) return reply({ configured: false })
    return reply({})
  })
})
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

function settings() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><GeneralTab /></QueryClientProvider>)
}
async function open() {
  settings()
  const panel = within(screen.getByRole('region', { name: 'MQTT broker' }))
  await panel.findByLabelText('Host')
  return panel
}
const edit = (field: HTMLElement, value: string) => fireEvent.change(field, { target: { value } })

it('loads the saved connection, previews current topics and sends only changed fields', async () => {
  const panel = await open()
  expect(screen.getByRole('link', { name: 'MQTT broker' })).toHaveAttribute('href', '#settings-mqtt')
  expect(request).toHaveBeenCalledExactlyOnceWith(path, 'GET', undefined)
  expect(panel.getByLabelText('Host')).toHaveValue(config.host)
  expect(panel.getByLabelText('Port')).toHaveValue(8883)
  expect(panel.getByLabelText('Username')).toHaveValue(config.username)
  expect(panel.getByLabelText('Use TLS')).toBeChecked()
  expect(panel.getByText('Password saved')).toBeVisible()
  expect(panel.queryByDisplayValue(mask)).toBeNull()
  expect(panel.getByText('shop/{printer}/status')).toBeVisible()
  const save = panel.getByRole('button', { name: 'Save' })
  expect(save).toBeDisabled()
  edit(panel.getByLabelText('Topic prefix'), 'new')
  for (const suffix of ['{printer}/status', '{printer}/job', 'alerts', 'test']) expect(panel.getByText('new/' + suffix)).toBeVisible()
  edit(panel.getByLabelText('Port'), '1883')
  edit(panel.getByLabelText('Port'), '8883')
  fireEvent.click(panel.getByLabelText('Use TLS'))
  request.mockResolvedValueOnce(reply({ status: 'ok' }))
  fireEvent.click(save)
  await panel.findByText('Settings saved!')
  expect(request).toHaveBeenLastCalledWith(path, 'PUT', { topic_prefix: 'new', use_tls: false })
  expect(save).toBeDisabled()
})

it('blocks the mask, changes a password, and removes it only on explicit request', async () => {
  const panel = await open()
  const save = panel.getByText('Save')
  fireEvent.click(panel.getByText('Change'))
  const field = panel.getByLabelText('Password')
  expect(field).toHaveAttribute('type', 'password')
  expect(field).toHaveValue('')
  edit(field, mask)
  expect(save).toBeDisabled()
  const replacement = crypto.randomUUID()
  edit(field, replacement)
  request.mockResolvedValueOnce(reply({ status: 'ok' }))
  fireEvent.click(save)
  await panel.findByText('Password saved')
  expect(request).toHaveBeenLastCalledWith(path, 'PUT', { password: replacement })
  expect(panel.queryByDisplayValue(replacement)).toBeNull()
  fireEvent.click(panel.getByText('Remove'))
  fireEvent.click(panel.getByText('Undo'))
  expect(save).toBeDisabled()
  fireEvent.click(panel.getByText('Remove'))
  request.mockResolvedValueOnce(reply({ status: 'ok' }))
  fireEvent.click(save)
  expect(await panel.findByLabelText('Password')).toHaveValue('')
  expect(request).toHaveBeenLastCalledWith(path, 'PUT', { password: '' })
})

it('accepts only whole ports from 1 through 65535 and requires saving before testing', async () => {
  const panel = await open()
  for (const value of ['', '0', '65536', '1.5', '1', '65535']) {
    edit(panel.getByLabelText('Port'), value)
    const valid = ['1', '65535'].includes(value)
    expect(panel.getByLabelText('Port').hasAttribute('aria-invalid')).toBe(!valid)
    expect(panel.getByText('Save').hasAttribute('disabled')).toBe(!valid)
    expect(panel.getByText('Test connection')).toBeDisabled()
  }
  expect(panel.getByText(/Save your changes before testing/)).toBeVisible()
  expect(request).toHaveBeenCalledOnce()
})

it('tests saved values with a one-time password, reports the broker refusal and clears the input', async () => {
  const panel = await open()
  const test = panel.getByText('Test connection')
  expect(test).toBeDisabled()
  const once = crypto.randomUUID()
  expect(panel.getByLabelText('Password for this test')).toHaveAccessibleDescription(/can’t use the saved password/)
  edit(panel.getByLabelText('Password for this test'), mask)
  expect(test).toBeDisabled()
  edit(panel.getByLabelText('Password for this test'), once)
  let finish!: (response: Response) => void
  request.mockReturnValueOnce(new Promise<Response>(resolve => { finish = resolve }))
  fireEvent.click(test)
  expect(panel.getByText('Testing...')).toBeDisabled()
  expect(request).toHaveBeenLastCalledWith(path + '/test', 'POST', {
    host: config.host, port: config.port, username: config.username, use_tls: true, topic_prefix: config.topic_prefix, password: once,
  })
  finish(reply({ success: false, message: 'MQTT broker refused the connection' }))
  await waitFor(() => expect(panel.getByRole('status')).toHaveTextContent('MQTT broker refused the connection'))
  expect(panel.getByLabelText('Password for this test')).toHaveValue('')
  edit(panel.getByLabelText('Host'), 'other.test')
  expect(panel.queryByText(/refused/)).toBeNull()
})

it('retries a failed load and tests a newly saved broker without sending a password', async () => {
  request.mockResolvedValueOnce(reply({}, 503))
  settings()
  const panel = within(screen.getByRole('region', { name: 'MQTT broker' }))
  request.mockResolvedValueOnce(reply({ ...config, host: '', username: '', password: '', port: 1883 }))
  fireEvent.click(await panel.findByText('Retry'))
  const host = await panel.findByLabelText('Host')
  expect(panel.getByText('Test connection')).toBeDisabled()
  edit(host, config.host)
  request.mockResolvedValueOnce(reply({ status: 'ok' }))
  fireEvent.click(panel.getByText('Save'))
  await panel.findByText('Settings saved!')
  expect(request).toHaveBeenLastCalledWith(path, 'PUT', { host: config.host })
  request.mockResolvedValueOnce(reply({ success: true, message: 'Connected and published test to shop/test' }))
  fireEvent.click(panel.getByText('Test connection'))
  await waitFor(() => expect(panel.getByRole('status')).toHaveTextContent('Connection successful'))
  expect(request).toHaveBeenLastCalledWith(path + '/test', 'POST', {
    host: config.host, port: 1883, username: '', use_tls: true, topic_prefix: config.topic_prefix,
  })
})

it('keeps the draft after save failure and never displays server text containing a password', async () => {
  request.mockResolvedValueOnce(reply({ ...config, password: '' }))
  const panel = await open()
  const replacement = crypto.randomUUID()
  edit(panel.getByLabelText('Password'), replacement)
  request.mockResolvedValueOnce(reply({ detail: replacement }, 400))
  fireEvent.click(panel.getByText('Save'))
  await panel.findByText('Save failed')
  expect(document.body).not.toHaveTextContent(replacement)
  expect(panel.getByText('Save')).toBeEnabled()
})

it.each([true, false])('the shared switch controls plugs with event entitlement %s', async licensed => {
  state.events = licensed
  const panel = await open()
  const events = panel.getByRole('switch', { name: /publish printer, job and alert events/i })
  if (licensed) {
    expect(events).toBeEnabled()
    expect(events).toHaveAccessibleName(/smart plugs/i)
  } else {
    expect(events).toBeDisabled()
    expect(panel.getByText('Enterprise')).toBeVisible()
  }
  fireEvent.click(panel.getByRole('switch', { name: /smart plugs/i }))
  request.mockResolvedValueOnce(reply({ status: 'ok' }))
  fireEvent.click(panel.getByText('Save'))
  await panel.findByText('Settings saved!')
  expect(request).toHaveBeenLastCalledWith(path, 'PUT', { enabled: true })
})

it.each([{ role: 'admin', group_id: 3 }, { role: 'operator', group_id: null }])('hides the panel and makes no request for $role in group $group_id', async user => {
  state.user = user
  settings()
  await screen.findByText('Spoolman Integration')
  expect(screen.queryByText('MQTT broker')).toBeNull()
  expect(request).not.toHaveBeenCalled()
})

it.each([null, 3])('shows the MQTT plug hint and links only for platform admins (group %s)', async group_id => {
  state.user.group_id = group_id
  render(<PrinterModal isOpen onClose={vi.fn()} onSubmit={vi.fn()} printer={{ id: 7, name: 'Printer', slot_count: 1, api_type: 'moonraker' }} />)
  const hint = 'MQTT plugs need the MQTT broker set in Settings'
  expect(screen.queryByText(hint)).toBeNull()
  fireEvent.change(screen.getByRole('option', { name: 'MQTT Plug' }).closest('select')!, { target: { value: 'mqtt' } })
  const line = screen.getByText(hint)
  if (group_id === null) expect(line.closest('a')).toHaveAttribute('href', '/settings?tab=general#settings-mqtt')
  else expect(line.closest('a')).toBeNull()
  expect(request).not.toHaveBeenCalled()
})
