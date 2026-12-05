import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, test, vi } from 'vitest'
import { getCurrentUser } from '../../permissions'
import WebhookSettings from './WebhookSettings'

vi.mock('../../permissions', () => ({ getCurrentUser: vi.fn() }))
vi.mock('../../LicenseContext', () => ({ useLicense: () => ({ hasFeature: () => true }) }))
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

test.each([null, 1])('camera photo preference for an administrator in group %s', async group_id => {
  vi.mocked(getCurrentUser).mockReturnValue({ username: 'admin', role: 'admin', group_id })
  const writes: unknown[] = []
  const fetcher = vi.fn(async (url, init) => {
    let result: unknown = []
    if (url === '/api/webhooks/network-setting') result = { allow_private: false }
    if (url === '/api/webhooks/photo-setting') {
      result = init?.method === 'PUT' ? JSON.parse(init.body) : { enabled: false }
      if (init?.method === 'PUT') writes.push(result)
    }
    return new Response(JSON.stringify(result), { headers: { 'Content-Type': 'application/json' } })
  })
  vi.stubGlobal('fetch', fetcher)
  render(<WebhookSettings />)
  await screen.findByText('No webhooks configured')
  const name = 'Attach a camera photo to alerts (Experimental)'
  if (group_id) {
    expect(screen.queryByRole('checkbox', { name })).toBeNull()
    expect(fetcher.mock.calls.some(([url]) => url === '/api/webhooks/photo-setting')).toBe(false)
  } else {
    const checkbox = screen.getByRole('checkbox', { name })
    await waitFor(() => expect(checkbox).toBeEnabled())
    expect(checkbox).not.toBeChecked()
    expect(screen.getByText(/Discord, Telegram, ntfy and Pushover webhooks/)).toHaveTextContent(
      'The image leaves this server. Never sent for controlled work or in ITAR mode.',
    )
    expect(screen.getByText(/Discord, Telegram, ntfy and Pushover webhooks/)).toHaveTextContent(
      'If a photo upload stalls, the alert is sent as text, up to about 15 seconds later.',
    )
    expect(screen.getByText(/Discord, Telegram, ntfy and Pushover webhooks/)).toHaveTextContent(
      'Photos are sent only for alerts about a print ODIN is running as an ordinary job on that printer. ' +
      'Alerts with no job, prints started outside ODIN, class prints, organisation prints and controlled work are text only.',
    )
    fireEvent.click(checkbox)
    await waitFor(() => expect(checkbox).toBeChecked())
    expect(writes).toEqual([{ enabled: true }])
  }
})
