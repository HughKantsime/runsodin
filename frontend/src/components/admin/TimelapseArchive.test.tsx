import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, expect, it, vi } from 'vitest'
import TimelapseArchive from './TimelapseArchive'

const principal = vi.hoisted(() => ({ role: 'admin', group_id: null as number | null }))
vi.mock('../../permissions', () => ({ getCurrentUser: () => principal }))
function show(folder = 'ready') {
  const fetch = vi.fn(async (_url: string, init: RequestInit = {}) => Response.json({
    folder, enabled: false, days: 14, verified: 2, bytes: 321, waiting: 1, failed: 1,
    reasons: ['The archive is full.'], kept: 3, delete_pending: 4, last_run: null,
    ...JSON.parse(String(init.body || '{}')),
  }))
  vi.stubGlobal('fetch', fetch)
  render(<QueryClientProvider client={new QueryClient()}><TimelapseArchive /></QueryClientProvider>)
  return fetch
}
afterEach(() => { cleanup(); vi.unstubAllGlobals(); principal.group_id = null })
it('hides installation settings from organization admins', () => {
  principal.group_id = 1
  expect(show()).not.toHaveBeenCalled()
})
it('explains setup when no folder is configured', async () => {
  show('not_set')
  expect(await screen.findByText(/ODIN_TIMELAPSE_ARCHIVE_DIR/)).toBeTruthy()
  expect(screen.queryByRole('checkbox')).toBeNull()
  expect(screen.getByText(/4 copies waiting to be deleted/i)).toBeTruthy()
})
it('shows the queue and saves the age and switch together', async () => {
  const fetch = show()
  expect(await screen.findByText(/The archive is full/)).toBeTruthy()
  expect(screen.getByText(/4 copies waiting to be deleted/i)).toBeTruthy()
  fireEvent.click(screen.getByRole('checkbox'))
  fireEvent.change(screen.getByRole('spinbutton'), { target: { value: '0' } })
  fireEvent.click(screen.getByRole('button', { name: /Save/ }))
  await waitFor(() => expect(fetch.mock.calls[1]?.[1]?.method).toBe('PUT'))
  expect(JSON.parse(String(fetch.mock.calls[1][1]?.body))).toEqual({ enabled: true, days: 0 })
})
