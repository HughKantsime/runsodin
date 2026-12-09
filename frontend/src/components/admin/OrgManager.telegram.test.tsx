// B217 d: the organisation webhook field says what Telegram needs, and a refusal is the server's own text.
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import OrgManager from './OrgManager'

const notices = vi.hoisted(() => ({ plain: vi.fn(), success: vi.fn(), error: vi.fn() }))
vi.mock('react-hot-toast', () => ({ default: Object.assign(notices.plain, notices) }))
vi.mock('../../permissions', () => ({ canDo: () => true, getCurrentUser: () => ({ id: 1, role: 'admin', group_id: null }), clearSensitiveBrowserState: vi.fn() }))

const state = { settings: {} as Record<string, unknown>, refusal: null as string | null, saved: [] as Record<string, unknown>[] }
function response(data: unknown, status = 200) {
  return { ok: status < 400, status, headers: new Headers(), json: async () => data, text: async () => JSON.stringify(data) }
}
beforeEach(() => {
  vi.clearAllMocks()
  state.settings = { webhook_type: 'generic', webhook_url: null, webhook_url_set: false, webhook_destination: null, quiet_hours_enabled: false }
  state.refusal = null
  state.saved = []
  vi.stubGlobal('fetch', vi.fn(async (url: unknown, options: any = {}) => {
    const path = String(url)
    if (path === '/api/orgs/17/settings' && (options.method || 'GET') !== 'GET') {
      state.saved.push(JSON.parse(options.body))
      return state.refusal ? response({ detail: state.refusal }, 400) : response(state.settings)
    }
    if (path === '/api/orgs/17/settings') return response(state.settings)
    if (path === '/api/orgs') return response([{ id: 17, name: 'Fixture organization', member_count: 1 }])
    return response([])
  }))
})
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

async function openSettings() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  render(<QueryClientProvider client={client}><OrgManager /></QueryClientProvider>)
  fireEvent.click(await screen.findByRole('button', { name: 'Organization settings' }))
  return screen.findByRole('combobox', { name: 'Webhook Type' })
}

it('other types keep the Webhook URL label and address placeholder', async () => {
  await openSettings()
  const field = screen.getByRole('textbox', { name: 'Webhook URL' })
  expect(field).toHaveAttribute('placeholder', 'https://...')
  expect(field).toHaveAttribute('type', 'url')
  expect(screen.queryByText('Bot token and chat')).not.toBeInTheDocument()
})

it('choosing Telegram relabels the field and asks for bot_token|chat_id', async () => {
  const type = await openSettings()
  fireEvent.change(type, { target: { value: 'telegram' } })
  const field = screen.getByRole('textbox', { name: 'Bot token and chat' })
  expect(field).toHaveAttribute('placeholder', 'bot_token|chat_id')
  expect(field).toHaveAttribute('type', 'text')
  expect(screen.getByText('Bot token and chat')).toBeInTheDocument()
  expect(screen.queryByText('Webhook URL')).not.toBeInTheDocument()
  expect(screen.queryByRole('textbox', { name: 'Webhook URL' })).not.toBeInTheDocument()

  fireEvent.change(type, { target: { value: 'discord' } })
  expect(screen.getByRole('textbox', { name: 'Webhook URL' })).toHaveAttribute('placeholder', 'https://...')
})

it('a stored Telegram type shows the Telegram field at once, and a stored value may be kept', async () => {
  state.settings = { ...state.settings, webhook_type: 'telegram', webhook_url_set: true, webhook_destination: 'Telegram chat' }
  await openSettings()
  const field = await screen.findByRole('textbox', { name: 'Bot token and chat' })
  await waitFor(() => expect(field).toHaveAttribute('placeholder', 'Leave blank to keep the current bot token and chat'))
})

it('sends the Telegram value as typed and shows the server refusal as is', async () => {
  state.refusal = 'Enter the Telegram bot token and chat as bot_token|chat_id.'
  const type = await openSettings()
  fireEvent.change(type, { target: { value: 'telegram' } })
  fireEvent.change(screen.getByRole('textbox', { name: 'Bot token and chat' }), { target: { value: 'fixture-token-without-chat' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save Settings' }))
  await waitFor(() => expect(notices.error).toHaveBeenCalledTimes(1))
  expect(notices.error).toHaveBeenCalledWith('Enter the Telegram bot token and chat as bot_token|chat_id.')
  expect(state.saved).toHaveLength(1)
  expect(state.saved[0]).toMatchObject({ webhook_type: 'telegram', webhook_url: 'fixture-token-without-chat' })
  // The typed value stays for correction.
  expect(screen.getByRole('textbox', { name: 'Bot token and chat' })).toHaveValue('fixture-token-without-chat')
})

it('a refusal for another type keeps its existing wording', async () => {
  state.refusal = 'Enter an https address.'
  await openSettings()
  fireEvent.change(screen.getByRole('textbox', { name: 'Webhook URL' }), { target: { value: 'http://example.test/hook' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save Settings' }))
  await waitFor(() => expect(notices.error).toHaveBeenCalledWith('Save settings failed: Enter an https address.'))
})

it.each([
  ['a stored address switched to Telegram', 'discord', 'telegram', 'Bot token and chat', 'bot_token|chat_id', 'Enter the bot token and chat'],
  ['a stored Telegram value switched to an address type', 'telegram', 'slack', 'Webhook URL', 'https://...', 'Enter the webhook URL'],
])('%s asks for the new value and does not save with the field blank', async (_name, stored, chosen, label, placeholder, message) => {
  state.settings = { ...state.settings, webhook_type: stored, webhook_url_set: true, webhook_destination: 'stored destination' }
  const type = await openSettings()
  await screen.findByText('Sends to stored destination')
  fireEvent.change(type, { target: { value: chosen } })
  const field = screen.getByRole('textbox', { name: label })
  expect(field).toHaveAttribute('placeholder', placeholder)
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Save Settings' }))
  expect(screen.getByRole('alert')).toHaveTextContent(message)
  expect(state.saved).toHaveLength(0)
  expect(notices.error).not.toHaveBeenCalled()

  const value = chosen === 'telegram' ? 'fixture-token|12345' : 'https://example.test/hook'
  fireEvent.change(field, { target: { value } })
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Save Settings' }))
  await waitFor(() => expect(state.saved).toHaveLength(1))
  expect(state.saved[0]).toMatchObject({ webhook_type: chosen, webhook_url: value })
})

it('switching between address types keeps the stored address and saves with the field blank', async () => {
  state.settings = { ...state.settings, webhook_type: 'discord', webhook_url_set: true, webhook_destination: 'stored destination' }
  const type = await openSettings()
  await screen.findByText('Sends to stored destination')
  fireEvent.change(type, { target: { value: 'slack' } })
  expect(screen.getByRole('textbox', { name: 'Webhook URL' })).toHaveAttribute('placeholder', 'Leave blank to keep the current address')
  fireEvent.click(screen.getByRole('button', { name: 'Save Settings' }))
  await waitFor(() => expect(state.saved).toHaveLength(1))
  expect(state.saved[0]).toMatchObject({ webhook_type: 'slack' })
  expect(state.saved[0]).not.toHaveProperty('webhook_url')
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
})
