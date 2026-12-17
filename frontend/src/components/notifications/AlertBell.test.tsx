import '../../test/preloadLocales'
import { I18nProvider } from '../../contexts/I18nContext'
import { formatDate } from '../../utils/shared'
import {act,cleanup,fireEvent,render,screen,waitFor,within} from '@testing-library/react'
import {afterEach,expect,test,vi} from 'vitest'
import {MemoryRouter, useLocation} from 'react-router-dom'
import AlertBell from './AlertBell'
import {alerts} from '../../api'
vi.mock('./alertTypeIcons', async importOriginal => {
  const original = await importOriginal<typeof import('./alertTypeIcons')>()
  return { alertTypeIcons: { ...original.alertTypeIcons, print_failed: () => <svg data-testid="shared-icon" /> } }
})
vi.mock('../../api',()=>({alerts:{unreadCount:vi.fn(),list:vi.fn(),markRead:vi.fn(),markAllRead:vi.fn()}}))
afterEach(()=>{cleanup();vi.clearAllMocks()})
test('confirmed alert change refreshes badge and unmount removes listener',async()=>{
 vi.mocked(alerts.unreadCount).mockResolvedValueOnce({unread_count:2}).mockResolvedValueOnce({unread_count:1})
 const view=render(<MemoryRouter><AlertBell/></MemoryRouter>)
 await screen.findByRole('button',{name:'Notifications, 2 unread'})
 act(()=>window.dispatchEvent(new Event('odin:alerts-changed')))
 await screen.findByRole('button',{name:'Notifications, 1 unread'})
 expect(alerts.unreadCount).toHaveBeenCalledTimes(2)
 view.unmount();act(()=>window.dispatchEvent(new Event('odin:alerts-changed')))
 expect(alerts.unreadCount).toHaveBeenCalledTimes(2)
})
test('late old count response cannot overwrite post-change badge',async()=>{
 let resolve:any;vi.mocked(alerts.unreadCount).mockImplementationOnce(()=>new Promise(done=>{resolve=done})).mockResolvedValueOnce({unread_count:1})
 render(<MemoryRouter><AlertBell/></MemoryRouter>);await waitFor(()=>expect(resolve).toBeTruthy())
 act(()=>window.dispatchEvent(new Event('odin:alerts-changed')));await screen.findByRole('button',{name:'Notifications, 1 unread'})
 await act(async()=>resolve({unread_count:2}));expect(screen.getByRole('button',{name:'Notifications, 1 unread'})).toBeTruthy()
})

test('shows the offline type icon in the dropdown', async () => {
  vi.mocked(alerts.unreadCount).mockResolvedValue({unread_count: 1})
  vi.mocked(alerts.list).mockResolvedValue([{ id: 1, alert_type: 'printer_offline', severity: 'critical',
    title: 'North stopped reporting', created_at: new Date().toISOString() }] as any)
  render(<MemoryRouter><AlertBell /></MemoryRouter>)
  fireEvent.click(await screen.findByRole('button', {name: 'Notifications, 1 unread'}))
  const row = await screen.findByRole('button', {name: /North stopped reporting/})
  expect(row.querySelector('.lucide-wifi-off')).toBeInTheDocument()
})

test('uses the shared type icon when one is configured', async () => {
  vi.mocked(alerts.unreadCount).mockResolvedValue({unread_count: 1})
  vi.mocked(alerts.list).mockResolvedValue([{ id: 2, alert_type: 'print_failed', severity: 'critical',
    title: 'Failed print', created_at: new Date().toISOString() }] as any)
  render(<MemoryRouter><AlertBell /></MemoryRouter>)
  fireEvent.click(await screen.findByRole('button', {name: 'Notifications, 1 unread'}))
  const row = await screen.findByRole('button', {name: /Failed print/})
  expect(within(row).getByTestId('shared-icon')).toBeInTheDocument()
})

test('opens Demand from a shortage warning with no spool', async () => {
  function Location() {
    const location = useLocation()
    return <output>{location.pathname}{location.search}</output>
  }
  vi.mocked(alerts.unreadCount).mockResolvedValue({unread_count: 1})
  vi.mocked(alerts.list).mockResolvedValue([{id: 3, is_read: true, alert_type: 'spool_low', severity: 'warning',
    title: 'Not enough PLA Black for queued prints', spool_id: null, metadata_json: {kind: 'demand_short'},
    created_at: new Date().toISOString()}] as any)
  render(<MemoryRouter><AlertBell/><Location/></MemoryRouter>)
  fireEvent.click(await screen.findByRole('button', {name: 'Notifications, 1 unread'}))
  fireEvent.click(await screen.findByRole('button', {name: /Not enough PLA Black/}))
  expect(screen.getByRole('status')).toHaveTextContent('/spools?view=demand')
})

test('formats the last offline sighting with the selected language', async () => {
  const seen = '2026-09-18T18:30:00Z'
  vi.mocked(alerts.unreadCount).mockResolvedValue({ unread_count: 1 })
  vi.mocked(alerts.list).mockResolvedValue([{ id: 1, alert_type: 'printer_offline', severity: 'critical',
    title: 'Offline', created_at: seen, message: 'Last seen at 2026-09-18 18:30 UTC. Check power.',
    metadata_json: { last_seen: seen } }] as any)
  localStorage.setItem('odin-locale', 'de')
  render(<MemoryRouter><I18nProvider localOnly><AlertBell /></I18nProvider></MemoryRouter>)
  localStorage.removeItem('odin-locale')
  fireEvent.click(screen.getByRole('button'))
  expect(await screen.findByText(`Last seen at ${formatDate(seen, 'de')}. Check power.`)).toBeVisible()
})
