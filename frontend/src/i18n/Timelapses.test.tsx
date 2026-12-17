import '../test/preloadLocales'
import { fireEvent, render, screen, waitFor, cleanup } from '@testing-library/react'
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
import { translator } from './translate'

vi.mock('../permissions', () => ({ canDo: () => true, getCurrentUser: () => ({ role: 'admin', group_id: null }) }))
const recording = { id: 7, printer_id: 3, printer_name: 'Ready', status: 'ready', frame_count: 1234,
  duration_seconds: 61.5, created_at: '2026-12-12T20:00:00Z' }

function mount(locale: 'de' | 'ja', children: React.ReactNode) {
  localStorage.setItem('odin-locale', locale)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  client.setQueryData(['auth', 'me'], { id: 1, username: 'Admin', role: 'admin', group_id: null })
  render(<QueryClientProvider client={client}><MemoryRouter><I18nProvider localOnly>{children}</I18nProvider></MemoryRouter></QueryClientProvider>)
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); localStorage.removeItem('odin-locale') })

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
