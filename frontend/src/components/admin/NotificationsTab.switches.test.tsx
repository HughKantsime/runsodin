import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import NotificationsTab from './NotificationsTab'

vi.mock('../../permissions', () => ({ getCurrentUser: () => ({ id: 1, role: 'admin', group_id: null }) }))
vi.mock('../../LicenseContext', () => ({ useLicense: () => ({ isPro: true, hasFeature: () => true }) }))
vi.mock('../../hooks/usePushNotifications', () => ({
  default: () => ({ isSupported: false, isSubscribed: false, permission: 'default', loading: false }),
}))

beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn((url: string) => {
    let body: unknown
    if (url === '/api/alert-preferences') body = [
      { alert_type: 'PRINT_FAILED', in_app: true, browser_push: false, email: false },
      { alert_type: 'spool_low', in_app: false, browser_push: true, email: true, threshold_value: 100 },
    ]
    else if (url === '/api/alert-preferences/first-layer-support') body = [
      { id: 1, name: 'North', support: 'yes' }, { id: 2, name: 'East', support: 'slicer' },
      { id: 3, name: 'West', support: 'no' }, { id: 4, name: 'South', support: 'yes' },
    ]
    else if (url === '/api/config/printer-offline') body = { grace_minutes: 5 }
    else if (url === '/api/config/pause-reminders') body = { enabled: true, first_hours: 2, repeat_hours: 12 }
    else if (url === '/api/smtp-config') body = { enabled: false }
    else if (url === '/api/config/temperature-alerts') body = {
      enabled: true, under_c: 15, over_c: 15, sustain_minutes: 2, warmup_minutes: 5,
      idle_hot_nozzle_c: 60, idle_hot_bed_c: 50, disabled_printer_ids: [],
    }
    else if (url.startsWith('/api/printers')) body = []
    else throw new Error(`Unexpected request: ${url}`)
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } }))
  }))
})
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

it.each(['Print Failed', 'Spool Low'])('names each channel for the displayed %s alert and links its requirement', async label => {
  render(<NotificationsTab />)
  const inApp = await screen.findByRole('switch', { name: `In-app alerts for ${label}` })
  const push = screen.getByRole('switch', { name: `Push alerts for ${label}` })
  const email = screen.getByRole('switch', { name: `Email alerts for ${label}` })
  expect(push).toHaveAccessibleDescription('Requires browser push setup')
  expect(email).toHaveAccessibleDescription('Email notifications require SMTP configuration below.')
  for (const control of [push, email]) {
    expect(document.getElementById(control.getAttribute('aria-describedby')!)).toBeInTheDocument()
  }
  expect(screen.queryByRole('switch', { name: 'Requires browser push setup' })).not.toBeInTheDocument()
  expect(screen.queryByRole('switch', { name: 'Requires SMTP configuration' })).not.toBeInTheDocument()
  const checked = inApp.getAttribute('aria-checked')
  fireEvent.click(inApp)
  expect(inApp).toHaveAttribute('aria-checked', checked === 'true' ? 'false' : 'true')
})

it('shows the printer error defaults and saves all three channel choices', async () => {
  render(<NotificationsTab />)
  expect(await screen.findByText('Printer errors')).toBeVisible()
  expect(screen.getByText('A printer reports an error, a temperature problem, or does not confirm a pause, resume or stop.')).toBeVisible()
  for (const [channel, checked] of [['In-app', 'true'], ['Push', 'true'], ['Email', 'false']]) {
    const control = screen.getByRole('switch', { name: `${channel} alerts for Printer errors` })
    expect(control).toHaveAttribute('aria-checked', checked)
    fireEvent.click(control)
  }
  fireEvent.click(screen.getByRole('button', { name: 'Save Preferences' }))
  await waitFor(() => expect(screen.getByText('Preferences saved!')).toBeVisible())
  const request = vi.mocked(fetch).mock.calls.find(([url, init]) =>
    url === '/api/alert-preferences' && init?.method === 'PUT')
  expect(JSON.parse(String(request?.[1]?.body)).preferences).toContainEqual({
    alert_type: 'printer_error', in_app: false, browser_push: false, email: true, threshold_value: null,
  })
})

it('keeps print starts off until selected and explains the bed temperature requirement', async () => {
  render(<NotificationsTab />)
  expect(await screen.findByText(/whether ODIN sent it or it was started at the printer/)).toBeVisible()
  expect(screen.getByText(/Printers that report no bed temperature send no alert/)).toBeVisible()
  for (const channel of ['In-app', 'Push', 'Email']) {
    expect(screen.getByRole('switch', { name: `${channel} alerts for Print started` })).toHaveAttribute('aria-checked', 'false')
  }
  fireEvent.click(screen.getByRole('switch', { name: 'Push alerts for Print started' }))
  fireEvent.click(screen.getByRole('button', { name: 'Save Preferences' }))
  await screen.findByText('Preferences saved!')
  const saved = vi.mocked(fetch).mock.calls.find(([url, init]) => url === '/api/alert-preferences' && init?.method === 'PUT')
  expect(JSON.parse(String(saved?.[1]?.body)).preferences).toContainEqual({
    alert_type: 'print_started', in_app: false, browser_push: true, email: false, threshold_value: null,
  })
})

it('saves system channels independently of printer maintenance', async () => {
  render(<NotificationsTab />)
  expect(await screen.findByText('Low disk space, failed backups and database problems. Sent to administrators.')).toBeVisible()
  expect(screen.getByText('When printer maintenance is overdue')).toBeVisible()
  for (const [channel, checked] of [['In-app', 'true'], ['Push', 'false'], ['Email', 'false']]) {
    const control = screen.getByRole('switch', { name: channel + ' alerts for System alerts' })
    expect(control).toHaveAttribute('aria-checked', checked)
    fireEvent.click(control)
  }
  fireEvent.click(screen.getByRole('button', { name: 'Save Preferences' }))
  await screen.findByText('Preferences saved!')
  const saved = vi.mocked(fetch).mock.calls.find(([url, init]) => url === '/api/alert-preferences' && init?.method === 'PUT')
  expect(JSON.parse(String(saved?.[1]?.body)).preferences).toEqual(expect.arrayContaining([
    { alert_type: 'system', in_app: false, browser_push: true, email: true, threshold_value: null },
    { alert_type: 'maintenance_overdue', in_app: true, browser_push: false, email: false, threshold_value: null },
  ]))
})

it('leaves first-layer alerts off and lists the visible printers by layer support', async () => {
  render(<NotificationsTab />)
  expect(await screen.findByText('Works on: North, South.')).toBeVisible()
  expect(screen.getByText(/MQTT republishing does not send this alert/)).toBeVisible()
  expect(screen.getByText('Needs layer information from the slicer: East.')).toBeVisible()
  expect(screen.getByText('Not available (the printer does not report layers): West.')).toBeVisible()
  for (const channel of ['In-app', 'Push', 'Email']) {
    expect(screen.getByRole('switch', { name: `${channel} alerts for First layer done` })).toHaveAttribute('aria-checked', 'false')
  }
  fireEvent.click(screen.getByRole('switch', { name: 'In-app alerts for First layer done' }))
  fireEvent.click(screen.getByRole('button', { name: 'Save Preferences' }))
  await screen.findByText('Preferences saved!')
  const saved = vi.mocked(fetch).mock.calls.find(([url, init]) => url === '/api/alert-preferences' && init?.method === 'PUT')
  expect(JSON.parse(String(saved?.[1]?.body)).preferences).toContainEqual({
    alert_type: 'first_layer_done', in_app: true, browser_push: false, email: false, threshold_value: null,
  })
})

it('names the SMTP master switch and retains its toggle behavior', async () => {
  render(<NotificationsTab />)
  const smtp = await screen.findByRole('switch', { name: 'Email notifications (SMTP)' })
  expect(smtp).toHaveAttribute('aria-checked', 'false')
  fireEvent.click(smtp)
  expect(smtp).toHaveAttribute('aria-checked', 'true')
})

it('gives every rendered switch an accessible name, including temperature alerts', async () => {
  render(<NotificationsTab />)
  await screen.findByRole('switch', { name: 'In-app alerts for Print Failed' })
  await screen.findByRole('switch', { name: 'Temperature anomaly alerts' })
  await waitFor(() => expect(screen.getAllByRole('switch')).toHaveLength(48))
  for (const control of screen.getAllByRole('switch')) expect(control).toHaveAccessibleName()
})

it('explains the spool level below the personal threshold and saves the slider value', async () => {
  render(<NotificationsTab />)
  const slider = await screen.findByRole('slider', { name: 'Spool Low threshold' })
  expect(slider).toHaveValue('100')
  expect(screen.getByText('When filament drops below threshold')).toBeVisible()
  expect(slider).toHaveAccessibleDescription('You are also alerted when a spool drops below its own low stock level, if that is higher than your level.')
  fireEvent.change(slider, { target: { value: '250' } })
  expect(screen.getByText('250g')).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: 'Save Preferences' }))
  await screen.findByText('Preferences saved!')
  const request = vi.mocked(fetch).mock.calls.find(([url, init]) => url === '/api/alert-preferences' && init?.method === 'PUT')
  expect(JSON.parse(String(request?.[1]?.body)).preferences).toContainEqual({
    alert_type: 'spool_low', in_app: false, browser_push: true, email: true, threshold_value: 250,
  })
})
