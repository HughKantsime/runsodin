import { QueryClient, QueryClientProvider, onlineManager } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import ProtectedRoute from './components/auth/ProtectedRoute'
import { reloadOnce } from './pageRecovery'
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
})
afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.unstubAllGlobals()
  sessionStorage.clear()
  vi.restoreAllMocks()
  vi.clearAllMocks()
  onlineManager.setOnline(true)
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
  expect(reload).not.toHaveBeenCalled()
  view.unmount()
  const first = mount(<Jobs />)
  await waitFor(() => expect(reload).toHaveBeenCalledOnce())
  expect(sessionStorage.getItem('odin.pageReload.one:/jobs')).toBe('1')
  first.unmount()
  mount(<Jobs />)
  expect(await screen.findByText('This page could not load. Reload the page to try again.')).toBeVisible()
  expect(screen.queryByText('Old chunk')).toBeNull()
  expect(reload).toHaveBeenCalledOnce()
  fireEvent.click(screen.getByRole('button', { name: 'Reload' }))
  expect(reload).toHaveBeenCalledTimes(2)
})

it('shares a reload across addresses, allows a new build and fails closed with blocked storage', () => {
  reloadOnce('/tv')
  reloadOnce('/overlay/:printerId')
  expect(reload).toHaveBeenCalledOnce()
  vi.stubGlobal('__APP_VERSION__', 'two')
  reloadOnce('/tv')
  expect(reload).toHaveBeenCalledTimes(2)
  vi.stubGlobal('sessionStorage', { setItem: () => { throw new Error('Blocked') } })
  reloadOnce('/jobs')
  expect(reload).toHaveBeenCalledTimes(2)
})

it('keeps private pages out of the offline shell', () => {
  onlineManager.setOnline(false)
  mount(<ProtectedRoute><p>Private data</p></ProtectedRoute>)
  expect(screen.getByRole('status')).toHaveTextContent('ODIN is not reachable.')
  expect(screen.queryByText('Private data')).toBeNull()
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
