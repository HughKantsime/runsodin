import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import AutomationHooks from './AutomationHooks'
import { automationHooks } from '../../api/automationHooks'
import { getCurrentUser } from '../../permissions'

const state = vi.hoisted(() => ({ licensed: true }))
vi.mock('../../LicenseContext', () => ({ useLicense: () => ({ hasFeature: () => state.licensed }) }))
vi.mock('../../permissions', () => ({ getCurrentUser: vi.fn() }))
vi.mock('../../api/organizations', () => ({ orgs: { list: vi.fn(async () => []) } }))
vi.mock('../../api/automationHooks', () => ({ automationHooks: {
  list: vi.fn(), create: vi.fn(), test: vi.fn(), history: vi.fn(), events: vi.fn(), enable: vi.fn(), remove: vi.fn(),
  settings: vi.fn(), setPrivate: vi.fn(),
} }))

function mount() {
  return render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <AutomationHooks />
  </QueryClientProvider>)
}

const hook = { id: 3, name: 'Workshop', events: ['print_failed'], is_enabled: true, target_url: 'https://example.test',
  disabled_reason: null, last_delivery_at: null }

beforeEach(() => {
  vi.resetAllMocks()
  state.licensed = true
  vi.mocked(getCurrentUser).mockReturnValue({ role: 'admin', group_id: 5 } as ReturnType<typeof getCurrentUser>)
  vi.mocked(automationHooks.events).mockResolvedValue([{ event: 'print_failed', label: 'Print failed' }])
  vi.mocked(automationHooks.list).mockResolvedValue([hook])
})
afterEach(cleanup)

it('shows scoped hooks, sends a test and expands the recent delivery', async () => {
  vi.mocked(automationHooks.test).mockResolvedValue({ id: 91 })
  vi.mocked(automationHooks.history).mockResolvedValue([{ id: 91, event: 'test', status: 'delivered', attempts: 1,
    last_status_code: 204, last_error: null, created_at: '2026-12-02T12:00:00Z', next_attempt_at: '', delivered_at: null }])
  mount()
  await screen.findByText('Workshop')
  expect(automationHooks.list).toHaveBeenCalledWith(5)
  fireEvent.click(screen.getByText('Send test'))
  await screen.findByText('Test delivery 91 queued.')
  fireEvent.click(screen.getByRole('button', { name: 'Recent deliveries' }))
  await screen.findByText(/Test delivery · delivered · Attempts 1 · HTTP 204/)
  expect(automationHooks.history).toHaveBeenCalledWith(3)
})

it('creates with selected events and shows the secret once', async () => {
  vi.mocked(automationHooks.create).mockResolvedValue({ id: 4, secret: 'example-one-time-value' })
  mount()
  fireEvent.click(screen.getByText('Add hook'))
  fireEvent.change(screen.getByLabelText('Web address'), { target: { value: 'https://example.test/events' } })
  fireEvent.click(await screen.findByLabelText('Print failed'))
  fireEvent.click(screen.getByText('Create hook'))
  await screen.findByText('This is shown once. ODIN signs every delivery with it.')
  expect(automationHooks.create).toHaveBeenCalledWith(5, { target_url: 'https://example.test/events', events: ['print_failed'], name: undefined })
  expect(screen.getByText('example-one-time-value')).toBeTruthy()
  const copy = vi.fn().mockResolvedValue(undefined)
  vi.stubGlobal('navigator', Object.assign(Object.create(navigator), { clipboard: { writeText: copy } }))
  try {
    fireEvent.click(screen.getByText('Copy secret'))
    await screen.findByText('Secret copied.')
    expect(copy).toHaveBeenCalledWith('example-one-time-value')
  } finally { vi.unstubAllGlobals() }
  fireEvent.click(screen.getByText('Dismiss'))
  expect(screen.queryByText('example-one-time-value')).toBeNull()
})

it('shows the disabled reason and can re-enable or delete with confirmation', async () => {
  vi.mocked(automationHooks.list).mockResolvedValue([{ ...hook, is_enabled: false, disabled_reason: 'Too many failed deliveries.' }])
  mount()
  await screen.findByText('Disabled · Too many failed deliveries.')
  fireEvent.click(screen.getByText('Enable'))
  await waitFor(() => expect(automationHooks.enable).toHaveBeenCalledWith(3, true))
  const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true)
  await waitFor(() => expect((screen.getByText('Delete') as HTMLButtonElement).disabled).toBe(false))
  fireEvent.click(screen.getByText('Delete'))
  expect(automationHooks.remove).not.toHaveBeenCalled()
  fireEvent.click(screen.getByText('Delete'))
  await waitFor(() => expect(automationHooks.remove).toHaveBeenCalledWith(3))
  confirm.mockRestore()
})

it.each(['unlicensed', 'viewer'])('hides setup for a %s caller', reason => {
  state.licensed = reason !== 'unlicensed'
  if (reason === 'viewer') vi.mocked(getCurrentUser).mockReturnValue({ role: 'viewer' } as ReturnType<typeof getCurrentUser>)
  mount()
  expect(screen.queryByText('Automation hooks')).toBeNull()
  expect(automationHooks.list).not.toHaveBeenCalled()
})

it('saves the installation network setting for a platform administrator', async () => {
  vi.mocked(getCurrentUser).mockReturnValue({ role: 'admin', group_id: null } as ReturnType<typeof getCurrentUser>)
  vi.mocked(automationHooks.settings).mockResolvedValueOnce({ allow_private: false }).mockResolvedValue({ allow_private: true })
  mount()
  const checkbox = screen.getByLabelText('Allow automation hooks to send to private network addresses') as HTMLInputElement
  await waitFor(() => expect(checkbox.disabled).toBe(false))
  fireEvent.click(checkbox)
  await waitFor(() => expect(checkbox.checked).toBe(true))
  expect(automationHooks.setPrivate).toHaveBeenCalledWith(true)
})
