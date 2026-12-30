import '../test/preloadLocales'
import { act, within, fireEvent, render, screen, waitFor, cleanup } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { I18nProvider } from '../contexts/I18nContext'
import Timelapses from '../pages/archives/Timelapses'
import DataRetentionSettings from '../components/admin/DataRetentionSettings'
import TimelapseArchive from '../components/admin/TimelapseArchive'
import TimelapseFrames from '../components/admin/TimelapseFrames'
import { describeTimelapseStatus } from '../components/printers/TimelapseStatusLine'
import { timelapses } from '../api/cameras'
import { requestMessage } from './requestError'
import { translator, type Locale } from './translate'

vi.mock('../permissions', () => ({ canDo: () => true, getCurrentUser: () => ({ role: 'admin', group_id: null }) }))
const recording = { id: 7, printer_id: 3, printer_name: 'Ready', status: 'ready', frame_count: 1234,
  duration_seconds: 61.5, created_at: '2026-12-12T20:00:00Z' }

function mount(locale: Locale, children: React.ReactNode) {
  localStorage.setItem('odin-locale', locale)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  client.setQueryData(['auth', 'me'], { id: 1, username: 'Admin', role: 'admin', group_id: null })
  render(<QueryClientProvider client={client}><MemoryRouter><I18nProvider localOnly>{children}</I18nProvider></MemoryRouter></QueryClientProvider>)
}

afterEach(() => { cleanup(); vi.useRealTimers(); vi.unstubAllGlobals(); localStorage.removeItem('odin-locale') })

async function prepareDelete(reply: (attempt: number) => Response, release = false, locale: Locale = 'en') {
  const t = translator(locale)
  const row = release ? { ...recording, needs_attention: true, leftovers: [{ relative_path: 'unknown.mp4' }] } : recording
  const requests: unknown[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === 'DELETE') {
      requests.push([url, init.method, init.headers])
      return reply(requests.length)
    }
    if (url.startsWith('/api/printers')) return Response.json([])
    if (url === '/api/timelapses/7') return Response.json(row, { headers: { ETag: '"verified"' } })
    return Response.json({ total: 1, timelapses: [row] })
  }))
  mount(locale, <Timelapses />)
  fireEvent.click(await screen.findByText(release ? t('tl.release', { id: 7 }) : t('tl.delete', { id: 7 })))
  return { requests, confirm: await screen.findByText(release ? t('tl.confirm_release') : t('tl.confirm_delete')) }
}

async function attemptDelete(reply: () => Response, release = false, locale: Locale = 'en') {
  const { requests, confirm } = await prepareDelete(attempt => attempt === 1 ? reply() : new Response(null, { status: 204 }), release, locale)
  fireEvent.click(confirm)
  await screen.findByRole('alert')
  return requests
}

it.each([false, true])('continues every ten seconds with the same recording version (release %s)', async release => {
  const { requests, confirm } = await prepareDelete(attempt => attempt === 3 ? new Response(null, { status: 204 }) : Response.json({
    detail: 'Server wording', error: { code: 'timelapse_delete_continues', retriable: true },
  }, { status: 503, headers: { 'Retry-After': '1' } }), release)
  vi.useFakeTimers()
  await act(async () => { fireEvent.click(confirm) })
  const dialog = within(screen.getByRole('alertdialog'))
  const request = [release ? '/api/timelapses/7?release=true' : '/api/timelapses/7', 'DELETE', { 'If-Match': '"verified"' }]
  expect(requests).toEqual([request])
  expect(dialog.getByRole('status')).toHaveTextContent("Deleting a long recording. This can take several minutes. Keep this page open. Other printers' recordings can miss frames while it runs.")
  for (const step of [2, 3]) {
    expect(dialog.getByRole('status')).toHaveTextContent('Step ' + step)
    expect(confirm).toBeDisabled()
    await act(async () => { await vi.advanceTimersByTimeAsync(9999) })
    expect(requests).toHaveLength(step - 1)
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    expect(requests).toHaveLength(step)
  }
  expect(screen.queryByRole('alertdialog')).toBeNull()
  expect(requests).toEqual([request, request, request])
  expect(vi.mocked(fetch).mock.calls.filter(([url]) => String(url).startsWith('/api/timelapses?'))).toHaveLength(3) // first load, partly deleted, done
})

it.each(['de', 'es', 'it', 'ja'] as const)('names the %s retry button in Foundry after Stop', async locale => {
  document.documentElement.dataset.themeFamily = 'foundry'
  try {
    const t = translator(locale)
    const { confirm } = await prepareDelete(() => Response.json({ error: { code: 'timelapse_delete_continues' } }, { status: 503 }), false, locale)
    vi.useFakeTimers()
    await act(async () => { fireEvent.click(confirm) })
    const dialog = within(screen.getByRole('alertdialog'))
    expect(dialog.getByRole('status')).toHaveTextContent(t('tl.delete_progress'))
    expect(dialog.getByRole('status')).toHaveTextContent(t('tl.delete_step', { step: 2 }))
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: t('tl.stop_delete') })) })
    const label = t('tl.retry_delete')
    expect(screen.getByRole('button', { name: label })).toBeEnabled()
    expect(screen.getByRole('alert').textContent).toBe(t('tl.delete_stopped', { retry: label }))
    expect(screen.getByRole('alert')).toHaveTextContent(label)
  } finally { delete document.documentElement.dataset.themeFamily }
})

it('localizes a busy deletion and waits for an explicit retry', async () => {
  const detail = 'The recording is busy. Please try again.'
  const requests = await attemptDelete(() => Response.json({
    detail, error: { code: 'http_error', detail, retriable: true },
  }, { status: 503, headers: { 'Retry-After': '1' } }), false, 'de')
  const dialog = within(screen.getByRole('alertdialog'))
  const t = translator('de')
  expect(dialog.getByRole('alert').textContent).toBe(t('tl.busy'))
  expect(requests).toHaveLength(1)
  fireEvent.click(dialog.getByRole('button', { name: t('tl.retry_delete') }))
  await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
  expect(requests).toEqual([requests[0], requests[0]])
})

it('explains an ordinary refusal with the support code and the plain deletion warning', async () => {
  await attemptDelete(() => Response.json({ detail: 'Timelapse retirement refused: manifest_limit' }, { status: 503 }))
  expect(screen.getByRole('alert').textContent).toBe('ODIN could not delete this recording. Try again. If it keeps failing, give support this code: manifest_limit.')
  expect(screen.getByText('Delete this recording and its captured files? This cannot be undone.')).toBeVisible()
})

it.each([
  ['The recordings folder changed after deletion started. This deletion cannot resume on the new copy.', 'tl.removal_interrupted'],
  ['ODIN could not verify the recording files. Check their contents and permissions before retrying.', 'tl.removal_unverified'],
] as const)('keeps the complete deletion explanation in German: %s', async (detail, key) => {
  await attemptDelete(() => Response.json({ detail }, { status: 503 }), false, 'de')
  const t = translator('de')
  expect(screen.getByRole('alert').textContent).toBe(t(key))
  if (key === 'tl.removal_unverified') {
    expect(within(screen.getByRole('alertdialog')).getByRole('button', { name: t('tl.retry_delete') })).toBeEnabled()
  }
})

it('closes the dialog and reloads the list when deletion cannot resume', async () => {
  const detail = 'The recordings folder changed after deletion started. This deletion cannot resume on the new copy.'
  const requests = await attemptDelete(() => Response.json({ detail }, { status: 503 }), false, 'de')
  expect(screen.queryByRole('alertdialog')).toBeNull()
  expect(screen.queryByRole('button', { name: translator('de')('tl.retry_delete') })).toBeNull()
  expect(vi.mocked(fetch).mock.calls.filter(([url]) => String(url).startsWith('/api/timelapses?'))).toHaveLength(2)
  expect(requests).toHaveLength(1)
})

it('explains an unknown JSON gateway error in German', async () => {
  await attemptDelete(() => Response.json({ detail: 'Gateway Timeout' }, { status: 504 }), false, 'de')
  expect(screen.getByRole('alert').textContent).toBe(translator('de')('tl.delete_error'))
})

it('preserves the detail of a client error', async () => {
  await attemptDelete(() => Response.json({ detail: 'Invalid lifetime If-Match' }, { status: 400 }), false, 'de')
  expect(screen.getByRole('alert').textContent).toBe('Invalid lifetime If-Match')
})

it.each([
  ['network failure', () => { throw new TypeError('Failed to fetch') }],
  ['unreadable response', () => new Response('Bad gateway', { status: 502 })],
  ['unexpected success', () => Response.json({})],
] as const)('explains an unknown deletion outcome after %s', async (_, reply) => {
  await attemptDelete(reply)
  expect(screen.getByRole('alert').textContent).toBe('ODIN could not confirm the deletion. It may already be done. Refresh the page to check.')
})

it('keeps the localized conflict message and requires a fresh selection', async () => {
  await attemptDelete(() => Response.json({ detail: { message: 'Conflict' } }, { status: 409 }), false, 'ja')
  expect(screen.getByRole('alert').textContent).toBe(translator('ja')('tl.files_changed'))
  expect(screen.queryByRole('alertdialog')).toBeNull()
})

it('keeps the release message for ordinary refusals', async () => {
  await attemptDelete(() => Response.json({ detail: 'Timelapse retirement refused: object_changed' }, { status: 503 }), true, 'de')
  expect(screen.getByRole('alert').textContent).toBe(translator('de')('tl.release_error'))
})

for (const locale of ['de', 'ja'] as const) {
  const t = translator(locale)
  it(`shows ${locale} recording, recheck and deletion labels while filtering by code`, async () => {
    const fetch = vi.fn(async (url: string) => {
      if (url.startsWith('/api/printers')) return Response.json([])
      if (url.startsWith('/api/timelapses/recheck-facts')) return Response.json({ results: [
        { timelapse_id: 7, status: 'refused', reason: 'digest_mismatch' },
        { timelapse_id: 8, status: 'refused', reason: 'future_reason' },
        { timelapse_id: 9, status: 'refused', reason: 'facts_differ:uid,mode' },
        { timelapse_id: 10, status: 'future_status' },
      ] })
      if (url === '/api/timelapses/7') return Response.json(recording, { headers: { ETag: '"verified"' } })
      return Response.json({ total: 2, timelapses: [recording, { ...recording, id: 8, status: 'constructor' }] })
    })
    vi.stubGlobal('fetch', fetch)
    mount(locale, <Timelapses />)
    expect(await screen.findByText(locale === 'de' ? 'Aufnahme 7: bereit, 1.234 Einzelbilder' : '録画 7：準備完了、1,234 フレーム')).toBeVisible()
    expect(screen.getByText(/constructor/)).toBeVisible()
    expect(screen.getAllByText('Ready')).toHaveLength(2)
    expect(screen.getAllByText(new Date(recording.created_at).toLocaleString(locale))).toHaveLength(2)
    expect(screen.getAllByText(locale === 'de' ? '1 Min. 1 Sek.' : '1分1秒')).toHaveLength(2)
    fireEvent.change(screen.getByLabelText(t('tl.status_filter')), { target: { value: 'ready' } })
    await waitFor(() => expect(fetch.mock.calls.some(([url]) => url.includes('status=ready'))).toBe(true))
    fireEvent.click(screen.getByText(t('tl.recheck')))
    expect(await screen.findByText(locale === 'de' ? /Prüfsumme/ : /チェックサム/)).toBeVisible()
    for (const code of [/future_reason/, /uid,mode/, /future_status/]) expect(screen.getByText(code)).toBeVisible()
    fireEvent.click(screen.getByText(t('tl.delete', { id: 7 })))
    expect(await screen.findByText(t('tl.delete_warning'))).toBeVisible()
  })

  it(`localizes ${locale} editor output and keeps decimal input and speed requests numeric`, async () => {
    const fetch = vi.fn(async (url: string, init?: RequestInit) => {
      if (url.startsWith('/api/printers')) return Response.json([])
      if (url === '/api/timelapses/7') return Response.json(recording, { headers: { ETag: '"verified"' } })
      if (url.endsWith('/speed')) return Response.json({ ...JSON.parse(String(init?.body)), phase: 'complete',
        frame_count: 2, duration_seconds: 1.125, playback_available: false })
      return Response.json({ total: 1, timelapses: [recording] })
    })
    vi.stubGlobal('fetch', fetch)
    mount(locale, <Timelapses />)
    fireEvent.click(await screen.findByText(t('tl.edit', { id: 7 })))
    expect(screen.getByRole('dialog', { name: t('tl.editor') })).toHaveTextContent(t('tl.edit_help'))
    await waitFor(() => expect(screen.getByLabelText(t('tl.end'))).toHaveValue(61.5))
    fireEvent.change(screen.getByLabelText(t('tl.start')), { target: { value: '0.5' } })
    expect(screen.getByLabelText(t('tl.start'))).toHaveValue(0.5)
    const option = screen.getByRole('option', { name: locale === 'de' ? '1,5x' : '1.5倍' })
    expect(option).toHaveValue('1.5')
    fireEvent.change(screen.getByLabelText(t('tl.speed')), { target: { value: '1.5' } })
    fireEvent.click(screen.getByText(t('tl.create_speed')))
    expect(await screen.findByText(locale === 'de' ? /2 Einzelbilder, 1,125 Sekunden/ : /2 フレーム、1.125 秒/)).toBeVisible()
    expect(JSON.parse(String(fetch.mock.calls.find(([url]) => url.endsWith('/speed'))?.[1]?.body))).toMatchObject({ multiplier: 1.5 })
  })

  it(`requires the ${locale} original removal confirmation and preserves server details`, async () => {
    const fetch = vi.fn(async (url: string, init?: RequestInit) => url.endsWith('timelapse-frames')
      ? Response.json({ remove_frames: false })
      : Response.json({ folder: 'ready', enabled: true, days: 14, verified: 1, bytes: 12345, eligible: 1, eligible_bytes: 12345,
        kept: 0, waiting: 0, failed: 0, archive_only: 1, reasons: ['Server message {name}'], ...JSON.parse(String(init?.body || '{}')) }))
    vi.stubGlobal('fetch', fetch)
    mount(locale, <><TimelapseArchive /><TimelapseFrames /></>)
    expect(await screen.findByText('Server message {name}')).toBeVisible()
    expect(screen.getByText(t('tl.frames_warning'))).toBeVisible()
    expect(screen.getByText(t('tl.only_copy'))).toBeVisible()
    expect(screen.getByText(t('tl.wait'))).toBeVisible()
    fireEvent.click(screen.getByRole('switch', { name: t('tl.remove') }))
    const save = screen.getByText(t('tl.save'))
    expect(save).toBeDisabled()
    const confirm = screen.getByRole('checkbox', { name: locale === 'de' ? /1 Aufnahme .*12\.345 Byte/ : /1 件.*12,345 バイト/ })
    expect(confirm).toHaveAccessibleName(locale === 'de' ? /einzige Kopie.*keine Videos.*24 Stunden/ : /コピーだけ.*動画は含まれません.*24 時間後/)
    fireEvent.click(confirm)
    fireEvent.click(save)
    await screen.findByText(t('tl.saved'))
    expect(JSON.parse(String(fetch.mock.calls.find(([, init]) => init?.method === 'PUT')?.[1]?.body))).toEqual({ enabled: true, days: 14, remove_original: true })
  })

  it(`shows the ${locale} retention period and explains a refused timelapse cleanup`, async () => {
    vi.stubGlobal('confirm', () => true)
    vi.stubGlobal('fetch', vi.fn(async (url: string) => url.endsWith('/cleanup')
      ? Response.json({ status: 'partial', deleted: {}, refused: { timelapses: { reason: 'lifetime_retirement_pending' } } })
      : Response.json({ completed_jobs_days: 0, audit_logs_days: 365, timelapses_days: 30, alert_history_days: 90 })))
    mount(locale, <DataRetentionSettings />)
    expect(await screen.findByLabelText(t('nav.timelapses'))).toHaveValue(30)
    expect(screen.getByText(t('tl.default_days'))).toBeVisible()
    fireEvent.click(screen.getByText(t('dataRetention.run_cleanup_now')))
    const result = await screen.findByRole('status')
    expect(result).toHaveTextContent(t('dataRetention.cleanup_partially_applied'))
    expect(result).toHaveTextContent(t('tl.retirement_pending'))
  })

  it(`translates ${locale} capture and client errors without translating server messages`, async () => {
    const status = { enabled: true, capturing: true, frames_captured: 1, last_frame_at: '2026-12-12T20:00:00Z', last_error: 'No frame.' }
    expect(describeTimelapseStatus(status, Date.parse(status.last_frame_at) + 120000, t))
      .toMatch(locale === 'de' ? /1 Einzelbild.*vor 2 Min.*No frame\./ : /1 フレーム.*2分前.*No frame\./)
    const message = 'Previous edit is unresolved'
    vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(Response.json({})).mockResolvedValueOnce(Response.json({ detail: message }, { status: 409 })))
    const read = () => timelapses.editReceipt(7, 'test').catch(error => requestMessage(error, t))
    expect(await read()).toBe(t('tl.previous'))
    expect(await read()).toBe(message)
  })
}
