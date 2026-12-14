import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, expect, it, vi } from 'vitest'
import TimelapseFrames from './TimelapseFrames'

const principal = vi.hoisted(() => ({ role: 'admin', group_id: null as number | null }))
vi.mock('../../permissions', async importOriginal => ({
  ...await importOriginal<typeof import('../../permissions')>(), getCurrentUser: () => principal,
}))

function show() {
  render(<QueryClientProvider client={new QueryClient()}><TimelapseFrames /></QueryClientProvider>)
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); principal.group_id = null })

it('keeps installation controls hidden from organization administrators', () => {
  principal.group_id = 3
  const fetch = vi.fn()
  vi.stubGlobal('fetch', fetch)
  show()
  expect(screen.queryByRole('checkbox')).toBeNull()
  expect(fetch).not.toHaveBeenCalled()
})

it('changes only the policy and scans only when requested', async () => {
  const totals = { count: 0, bytes: 0 }
  const fetch = vi.fn(async (url: string, init: RequestInit = {}) => {
    const result = url.endsWith('/storage')
      ? { ready: { count: 3, bytes: 920 }, capturing: totals, failed: totals, attention: totals,
          partial: true, issues: [{ id: 91, reason: 'The video could not be verified.' }] }
      : init.body ? JSON.parse(String(init.body)) : { remove_frames: false }
    return Response.json(result)
  })
  vi.stubGlobal('fetch', fetch)
  show()
  const checkbox = screen.getByRole<HTMLInputElement>('checkbox', { name: 'Remove frames after the video is made' })
  await waitFor(() => expect(checkbox.disabled).toBe(false))
  expect(checkbox.checked).toBe(false)
  fireEvent.click(checkbox)
  await waitFor(() => expect(checkbox.checked).toBe(true))
  expect(fetch).toHaveBeenCalledTimes(2)
  expect(fetch.mock.calls[1][1]).toMatchObject({ method: 'PUT', body: '{"remove_frames":true}' })
  fireEvent.click(screen.getByRole('button', { name: 'Check frame storage' }))
  expect(await screen.findByText('At least 3 frames · 920 bytes')).toBeTruthy()
  expect(screen.getByText(/Recording 91/)).toBeTruthy()
  expect(fetch.mock.calls[2][0]).toBe('/api/config/timelapse-frames/storage')
})

it('leaves the setting off and explains a failed save', async () => {
  vi.stubGlobal('fetch', async (_url: string, init: RequestInit) =>
    init.method === 'PUT' ? Response.json({}, { status: 503 }) : Response.json({ remove_frames: false }))
  show()
  const checkbox = screen.getByRole<HTMLInputElement>('checkbox')
  await waitFor(() => expect(checkbox.disabled).toBe(false))
  fireEvent.click(checkbox)
  expect(await screen.findByText('Could not confirm the change.')).toBeTruthy()
  expect(checkbox.checked).toBe(false)
})
