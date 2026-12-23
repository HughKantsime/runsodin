import { StrictMode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { PageLoadError, reloadOnce } from './pageRecovery'
import { Boundary, Dashboard, Jobs, Visit, warmLink } from './routePages'

const loads = vi.hoisted(() => ({
  visit: vi.fn(), dashboard: vi.fn(), education: vi.fn(), jobs: vi.fn(), printers: vi.fn(), settings: vi.fn(),
}))
vi.mock('./pages/printers/Visit', async () => {
  await loads.visit()
  throw new Error('Old page')
})
vi.mock('./pages/dashboard/Dashboard', async () => {
  await loads.dashboard()
  return { default: () => <h1>Dashboard</h1> }
})
vi.mock('./pages/education/EducationWorkbench', async () => {
  await loads.education()
  return { default: () => null }
})
vi.mock('./pages/jobs/Jobs', () => {
  loads.jobs()
  const error = new Error('Old chunk')
  window.dispatchEvent(Object.assign(new Event('vite:preloadError', { cancelable: true }), { payload: error }))
  throw error
})
vi.mock('./pages/printers/Printers', () => { loads.printers(); return { default: () => null } })
vi.mock('./pages/admin/Settings', () => { loads.settings(); return { default: () => null } })

const reload = vi.fn()
const idle = vi.fn()
beforeEach(() => {
  vi.stubGlobal('__APP_VERSION__', 'one')
  vi.stubGlobal('requestIdleCallback', idle)
  vi.stubGlobal('cancelIdleCallback', vi.fn())
  vi.stubGlobal('location', { origin: location.origin, reload })
  vi.stubGlobal('fetch', vi.fn(async () => new Response()))
})
afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.unstubAllGlobals()
  sessionStorage.clear()
  vi.restoreAllMocks()
  vi.clearAllMocks()
})

function mount(children: React.ReactNode) {
  return render(<QueryClientProvider client={new QueryClient()}>
    <MemoryRouter>
      <nav onFocus={warmLink} onMouseOver={warmLink}>
        <a href="/education">Education</a>
        <a href="/printers"><span>Printers</span></a>
        <a href="/settings">Settings</a>
        <a href="/jobs">Jobs</a>
      </nav>
      <Boundary warmMenu>{children}</Boundary>
    </MemoryRouter>
  </QueryClientProvider>)
}

it.each([{ saveData: true }, { effectiveType: '2g' }, { effectiveType: 'slow-2g' }])(
  'skips speculative requests on a limited connection %j', async connection => {
    vi.stubGlobal('navigator', { onLine: true, connection })
    mount(<p>Ready</p>)
    fireEvent.focus(screen.getByText('Settings'))
    fireEvent.mouseOver(screen.getByText('Printers'))
    await vi.dynamicImportSettled()
    expect(idle).not.toHaveBeenCalled()
    expect(loads.settings).not.toHaveBeenCalled()
    expect(loads.printers).not.toHaveBeenCalled()
  },
)

it('keeps navigation available, waits for the first page, then warms one link at a time until unmount', async () => {
  vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false)
  let finish!: () => void
  let release!: () => void
  loads.dashboard.mockReturnValueOnce(new Promise<void>(resolve => { finish = resolve }))
  loads.education.mockReturnValueOnce(new Promise<void>(resolve => { release = resolve }))
  const view = mount(<Dashboard />)
  expect(screen.getByRole('status')).toHaveTextContent('Loading...')
  expect(screen.getByRole('navigation')).toBeVisible()
  expect(idle).not.toHaveBeenCalled()
  await act(async () => { finish() })
  await screen.findByRole('heading', { name: 'Dashboard' })
  expect(screen.queryByRole('status')).toBeNull()
  expect(loads.education).not.toHaveBeenCalled()
  const done = idle.mock.calls[0][0]()
  await waitFor(() => expect(loads.education).toHaveBeenCalledOnce())
  expect(loads.jobs).not.toHaveBeenCalled()
  expect(loads.printers).not.toHaveBeenCalled()
  expect(loads.settings).not.toHaveBeenCalled()
  fireEvent.mouseOver(screen.getByText('Printers'))
  fireEvent.focus(screen.getByText('Settings'))
  await waitFor(() => expect(loads.printers).toHaveBeenCalledOnce())
  expect(loads.settings).toHaveBeenCalledOnce()
  view.unmount()
  release()
  await done
  expect(loads.jobs).not.toHaveBeenCalled()
})

it('ignores speculative failures, reloads only the mounted route once and offers manual reload', async () => {
  vi.spyOn(console, 'error').mockImplementation(() => {})
  const view = mount(<p>Working</p>)
  fireEvent.focus(screen.getByText('Jobs'))
  await vi.dynamicImportSettled()
  expect(loads.jobs).toHaveBeenCalledOnce()
  expect(fetch).not.toHaveBeenCalled()
  expect(reload).not.toHaveBeenCalled()
  view.unmount()
  const first = mount(<Jobs />)
  await waitFor(() => expect(reload).toHaveBeenCalledOnce())
  expect(fetch).toHaveBeenCalledWith('/index.html', { cache: 'no-store', redirect: 'error', signal: expect.any(AbortSignal) })
  expect(Object.keys(sessionStorage)).toEqual(['odin.pageReload'])
  expect(sessionStorage.getItem('odin.pageReload')).toMatch(/^\d+$/)
  first.unmount()
  mount(<Jobs />)
  expect(await screen.findByText('This page could not load. Reload the page to try again.')).toBeVisible()
  expect(screen.queryByText('Old chunk')).toBeNull()
  expect(reload).toHaveBeenCalledOnce()
  fireEvent.click(screen.getByRole('button', { name: 'Reload' }))
  expect(reload).toHaveBeenCalledTimes(2)
})

it('shares a minute across builds and allows recovery again even on a local-only machine', async () => {
  vi.useFakeTimers()
  vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false)
  await reloadOnce()
  vi.stubGlobal('__APP_VERSION__', 'two')
  vi.advanceTimersByTime(10_000)
  await reloadOnce()
  expect(reload).toHaveBeenCalledOnce()
  vi.advanceTimersByTime(51_000)
  await reloadOnce()
  expect(reload).toHaveBeenCalledTimes(2)
  expect(sessionStorage.getItem('odin.pageReload')).toBe(String(Date.now()))
})

it('does not reload twice when two checks finish together', async () => {
  await Promise.all([reloadOnce(), reloadOnce()])
  expect(reload).toHaveBeenCalledOnce()
})

it.each(['getItem', 'setItem'] as const)('leaves reload to the user when storage blocks %s', async method => {
  const blocked = vi.fn(() => { throw new Error('Blocked') })
  vi.stubGlobal('sessionStorage', { getItem: () => null, [method]: blocked })
  await reloadOnce()
  expect(blocked).toHaveBeenCalledOnce()
  expect(reload).not.toHaveBeenCalled()
})

function FailedPage(): never {
  throw new PageLoadError('/jobs')
}

it.each(['rejection', '502'])('keeps the explanation and manual reload after a server %s', async failure => {
  vi.spyOn(console, 'error').mockImplementation(() => {})
  if (failure === '502') vi.mocked(fetch).mockResolvedValueOnce(new Response(null, { status: 502 }))
  else vi.mocked(fetch).mockRejectedValueOnce(new Error('No answer'))
  await act(async () => { mount(<FailedPage />) })
  expect(fetch).toHaveBeenCalledOnce()
  expect(reload).not.toHaveBeenCalled()
  expect(sessionStorage.length).toBe(0)
  expect(screen.getByText('This page could not load. Reload the page to try again.')).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: 'Reload' }))
  expect(reload).toHaveBeenCalledOnce()
})

it.each(['timeout', 'navigation'])('ignores a late server response after %s', async reason => {
  vi.spyOn(console, 'error').mockImplementation(() => {})
  vi.useFakeTimers()
  let finish!: (response: Response) => void
  vi.mocked(fetch).mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
  const view = mount(<FailedPage />)
  const signal = vi.mocked(fetch).mock.calls[0][1]!.signal!
  vi.advanceTimersByTime(4999)
  expect(signal.aborted).toBe(false)
  if (reason === 'navigation') view.unmount()
  else {
    vi.advanceTimersByTime(1)
    expect(screen.getByRole('button', { name: 'Reload' })).toBeVisible()
  }
  expect(signal.aborted).toBe(true)
  await act(async () => { finish(new Response()) })
  expect(reload).not.toHaveBeenCalled()
  expect(sessionStorage.length).toBe(0)
})

it('still recovers a failed page on initial mount in Strict Mode', async () => {
  vi.spyOn(console, 'error').mockImplementation(() => {})
  await act(async () => {
    render(<StrictMode><MemoryRouter><Boundary><FailedPage /></Boundary></MemoryRouter></StrictMode>)
  })
  expect(reload).toHaveBeenCalledOnce()
})

it('keeps the loading text and offers manual reload only after 15 seconds', () => {
  vi.useFakeTimers()
  const pending = new Promise(() => {})
  function Stalled(): never { throw pending }
  mount(<Stalled />)
  act(() => { vi.advanceTimersByTime(14_999) })
  expect(screen.queryByRole('button', { name: 'Reload' })).toBeNull()
  act(() => { vi.advanceTimersByTime(1) })
  expect(screen.getByRole('status')).toHaveTextContent('Loading...')
  expect(reload).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: 'Reload' }))
  expect(reload).toHaveBeenCalledOnce()
})

it('cancels the fallback timer on leaving the signed-in shell', () => {
  vi.stubGlobal('requestIdleCallback', undefined)
  const start = vi.spyOn(window, 'setTimeout')
  const cancel = vi.spyOn(window, 'clearTimeout')
  const view = mount(<p>Ready</p>)
  const index = start.mock.calls.findIndex(([, delay]) => delay === 1500)
  expect(index).toBeGreaterThanOrEqual(0)
  view.unmount()
  expect(cancel).toHaveBeenCalledWith(start.mock.results[index].value)
})

it('does not reload when a previous route fails after navigation', async () => {
  let finish!: () => void
  loads.visit.mockReturnValueOnce(new Promise<void>(resolve => { finish = resolve }))
  const view = mount(<Visit />)
  await waitFor(() => expect(loads.visit).toHaveBeenCalledOnce())
  view.unmount()
  mount(<input defaultValue="Draft" />)
  await act(async () => { finish(); await vi.dynamicImportSettled() })
  expect(screen.getByDisplayValue('Draft')).toBeVisible()
  expect(reload).not.toHaveBeenCalled()
})
