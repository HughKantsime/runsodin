import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import toast from 'react-hot-toast'
import { afterEach, expect, it, vi } from 'vitest'
import { fetchAPI } from '../../api/client'
import { clearSensitiveBrowserState } from '../../permissions'
import { SelectionForm } from './LicenseSelection'
import LicenseTab from './LicenseTab'

vi.mock('../../permissions', () => ({ clearSensitiveBrowserState: vi.fn() }))
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

const policy = {
  revision: 7, printers: [8, 9], users: [1, 2], recovery_user_id: 1,
  rollout_enabled: true, enforcing: true, allowance: { printers: 2, users: 2 },
  exempt_attempts: { 10: { kind: 'observed' } },
}

function openTab(role = 'admin', group_id: number | null = null, flag = true, failure: number | 'printing' = 0) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, queryFn: async () => null } } })
  client.setQueryData(['auth', 'me'], { id: 1, role, group_id })
  const saves: unknown[] = []
  const requests: string[] = []
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, options) => {
    requests.push(String(url))
    switch (url) {
      case '/api/license':
        return Response.json({ tier: 'education', valid: true, managed_externally: true, fleet_lock_rollout_enabled: flag })
      case '/api/license/selection':
        if (failure === 403) return Response.json({ detail: 'Interactive sessions only' }, { status: 403 })
        if (options?.method === 'PUT') {
          const body = JSON.parse(String(options.body))
          saves.push(body)
          if (failure === 'printing') {
            if (!body.confirmed_printers?.includes(9)) return Response.json({ detail: {
              code: 'license_print_confirmation_required', resource_id: 9, message: 'This printer is printing.',
            } }, { status: 422 })
            return Response.json(policy)
          }
          if (failure) return Response.json({ detail: { message: 'Review your choices.' } }, { status: failure })
        }
        return Response.json(saves.length && failure === 409 ? { ...policy, revision: 8, printers: [9, 10] } : policy)
      case '/api/printers?active_only=true':
        return Response.json([{ id: 8, name: 'North', gcode_state: 'RUNNING' }, { id: 9, name: 'West' }, { id: 10, name: 'East' }])
      case '/api/users':
        return Response.json(['Alex', 'Sam', 'Lou', 'Inactive'].map((username, i) => ({ id: i + 1, username, is_active: i !== 3 })))
      default: throw new Error(String(url))
    }
  })
  render(<QueryClientProvider client={client}><LicenseTab /></QueryClientProvider>)
  return { saves, requests }
}

it.each([
  ['admin', null, false], ['admin', 1, true], ['operator', 1, true], ['student', 1, true],
] as const)('hides the picker for %s in group %s with rollout %s', async (role, group, flag) => {
  const { requests } = openTab(role, group, flag)
  await screen.findByText(/This deployment mounts/)
  expect(requests).toEqual(['/api/license'])
  expect(screen.queryByText('Save choices')).toBeNull()
})

it('waits for the interactive-session check before requesting rosters', async () => {
  const { requests } = openTab('admin', null, true, 403)
  await waitFor(() => expect(requests).toContain('/api/license/selection'))
  await waitFor(() => expect(screen.queryByText('Loading choices…')).toBeNull())
  expect(requests).toEqual(['/api/license', '/api/license/selection'])
  expect(screen.queryByText('Save choices')).toBeNull()
})

it('keeps the recovery seat, confirms a running print, enforces both caps and sends both ordered lists', async () => {
  const { saves } = openTab()
  const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true)
  await screen.findByText('Finishing current print')
  expect(screen.getByText(/Choose the 2 printers that stay active/)).toBeInTheDocument()
  expect(screen.getByRole('checkbox', { name: /Alex/ })).toBeDisabled()
  expect(screen.getByRole('checkbox', { name: /East/ })).toBeDisabled()
  expect(screen.getByLabelText('Lou')).toBeDisabled()
  expect(screen.queryByLabelText('Inactive')).toBeNull()
  fireEvent.click(screen.getByLabelText('North'))
  expect(screen.getByLabelText('North')).toBeChecked()
  fireEvent.click(screen.getByLabelText('North'))
  expect(confirm).toHaveBeenCalledTimes(2)
  expect(screen.getByText('Save choices')).toBeDisabled()
  fireEvent.click(screen.getByRole('checkbox', { name: /East/ }))
  fireEvent.click(screen.getByRole('button', { name: 'Move East up' }))
  fireEvent.click(screen.getByLabelText('Sam'))
  fireEvent.click(screen.getByLabelText('Lou'))
  fireEvent.click(screen.getByText('Save choices'))
  await screen.findByText('Your choices were saved.')
  expect(saves).toEqual([{ printers: [10, 9], users: [1, 3], expected_revision: 7, confirmed_printers: [8] }])
})

it.each([false, true])('does not infer confirmation from a status refresh, previously reselected %s', async reselected => {
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true)
  const send = vi.spyOn(globalThis, 'fetch').mockResolvedValue(Response.json(policy))
  const reload = vi.fn()
  const form = (printing: boolean) => <SelectionForm reload={reload} roster={{
    policy,
    printers: ['North', 'West', 'East'].map((name, i) => ({ id: i + 8, name, printing: i === 1 && printing, finishing: false })),
    users: [{ id: 1, name: 'Alex', recovery: true }, { id: 2, name: 'Sam', recovery: false }],
  }} />
  const view = render(form(reselected))
  if (reselected) {
    fireEvent.click(screen.getByLabelText('West'))
    fireEvent.click(screen.getByLabelText('West'))
    view.rerender(form(false))
  }
  fireEvent.click(screen.getByLabelText('West'))
  fireEvent.click(screen.getByLabelText('East'))
  view.rerender(form(true))
  fireEvent.click(screen.getByText('Save choices'))
  await waitFor(() => expect(reload).toHaveBeenCalled())
  expect(confirm).toHaveBeenCalledTimes(reselected ? 1 : 0)
  expect(JSON.parse(String(send.mock.calls[0][1]?.body))).toEqual({ printers: [8, 10], users: [1, 2], expected_revision: 7 })
})

it.each([true, false])('asks before saving a newly printing printer, confirmation %s', async accepted => {
  const { saves } = openTab('admin', null, true, 'printing')
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(accepted)
  fireEvent.click(await screen.findByLabelText('West'))
  fireEvent.click(screen.getByRole('checkbox', { name: /East/ }))
  expect(confirm).not.toHaveBeenCalled()
  fireEvent.click(screen.getByText('Save choices'))
  await waitFor(() => expect(confirm).toHaveBeenCalledWith(expect.stringContaining('West')))
  const body = { printers: [8, 10], users: [1, 2], expected_revision: 7 }
  if (accepted) {
    await screen.findByText('Your choices were saved.')
    expect(saves).toEqual([body, { ...body, confirmed_printers: [9] }])
  } else {
    await waitFor(() => expect(screen.getByText('Save choices')).toBeEnabled())
    expect(saves).toEqual([body])
    expect(screen.getByLabelText('West')).not.toBeChecked()
  }
})

it('reloads a conflict without retrying the write', async () => {
  const { saves } = openTab('admin', null, true, 409)
  fireEvent.click(await screen.findByText('Save choices'))
  await screen.findByText(/latest choices have been loaded/)
  expect(screen.getByRole('checkbox', { name: /East/ })).toBeChecked()
  expect(screen.getByLabelText('North')).not.toBeChecked()
  expect(saves).toHaveLength(1)
})

it('keeps edits and shows the reason for a 422', async () => {
  const { saves } = openTab('admin', null, true, 422)
  fireEvent.click(await screen.findByLabelText('Sam'))
  fireEvent.click(screen.getByLabelText('Lou'))
  fireEvent.click(screen.getByText('Save choices'))
  await screen.findByText('Review your choices.')
  expect(screen.getByLabelText('Lou')).toBeChecked()
  expect(saves).toHaveLength(1)
})

it('shows the server message for a printer lock and keeps the typed code and session', async () => {
  const message = 'This printer is locked by the license.'
  const code = 'license_printer_locked'
  vi.stubGlobal('location', { href: '/printers/9' })
  const show = vi.spyOn(toast, 'error').mockReturnValue('shown')
  vi.spyOn(globalThis, 'fetch').mockResolvedValue(Response.json({ detail: { message, code } }, {
    status: 403, headers: { 'X-ODIN-License-Lock': code },
  }))
  await expect(fetchAPI('/printers/9/lights', { method: 'POST' })).rejects.toMatchObject({ status: 403, code, message })
  expect(show).toHaveBeenCalledWith(message, expect.anything())
  expect(clearSensitiveBrowserState).not.toHaveBeenCalled()
  expect(window.location.href).toBe('/printers/9')
})
