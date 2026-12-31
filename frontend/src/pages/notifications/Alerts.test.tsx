import {act,cleanup,fireEvent,render,screen,waitFor} from '@testing-library/react'
import {afterEach,beforeEach,expect,onTestFinished,test,vi} from 'vitest'
import {MemoryRouter} from 'react-router-dom'
import {onlineManager,QueryClient,QueryClientProvider} from '@tanstack/react-query'
import Alerts from './Alerts'
import {alerts as api, fetchAPI, printers} from '../../api'
import {getCurrentUser} from '../../permissions'
import type {Alert, AlertType} from '../../types/notification'
import toast from 'react-hot-toast'
vi.mock('../../api',()=>({alerts:{unreadCount:vi.fn(async()=>({unread_count:1})),list:vi.fn(),remove:vi.fn(),markRead:vi.fn(),markAllRead:vi.fn(),dismiss:vi.fn()},fetchAPI:vi.fn(async()=>({user_digest:null})),approveJob:vi.fn(),rejectJob:vi.fn(),printers:{list:vi.fn()}}))
vi.mock('../../permissions',()=>({getCurrentUser:vi.fn()}))
const row={id:701,title:'Synthetic retained alert',message:'Synthetic details',severity:'info',alert_type:'print_complete',is_read:false,created_at:'2026-10-11T12:00:00'}
function show() {
  const client = new QueryClient({defaultOptions:{queries:{retry:false}}})
  render(<QueryClientProvider client={client}><MemoryRouter><Alerts/></MemoryRouter></QueryClientProvider>)
  return client
}
beforeEach(()=>{vi.mocked(api.list).mockResolvedValue([row] as any);vi.mocked(getCurrentUser).mockReturnValue({username:'Synthetic operator',role:'operator'});vi.mocked(api.remove).mockResolvedValue({status:"ok",alert_id:701})})
afterEach(()=>{cleanup();vi.clearAllMocks();vi.mocked(api.list).mockReset();vi.mocked(api.markRead).mockReset()})
test('caches the default All page under the signed-in user’s unfiltered list key', async () => {
  vi.mocked(getCurrentUser).mockReturnValue({ id: 1, username: 'Admin', role: 'admin' })
  const client = show()
  await screen.findByText(row.title)
  expect(client.getQueryData(['alerts', 'list', 'all', undefined, 1])).toStrictEqual({
    pages: [{ rows: [row], next: undefined }], pageParams: [{}],
  })
})

test.each(['printer_error', 'PRINTER_ERROR'])('shows the server’s %s alert in the list', async (alertType) => {
 const alert = {
   ...row, user_id:1, alert_type:alertType as AlertType, severity:'warning' as const,
   title:'Printer command not confirmed', message:'Check the printer before trying again.',
   is_dismissed:false, printer_id:9, printer_name:'Printer 9', job_id:null, job_name:null,
   spool_id:null, spool_name:null, metadata_json:{kind:'control_timeout'},
 }
 vi.mocked(api.list).mockResolvedValue([alert])
 show()
 expect(await screen.findByText(alert.title)).toBeVisible()
 expect(screen.getByText(alert.message)).toBeVisible()
})

test.each([
 ['backup_failed', 'Database Backups', '/settings?tab=system#backups'],
 ['database_integrity', 'Database Backups', '/settings?tab=system#backups'],
 ['disk_space_low', 'View Timelapses', '/timelapses'],
 ['maintenance_task', 'View Maintenance', '/maintenance'],
 [undefined, 'View Maintenance', '/maintenance'],
])('opens the right page for maintenance-classified alerts (%s)', async (kind, label, href) => {
 vi.mocked(api.list).mockResolvedValue([{...row, alert_type:'maintenance_overdue', metadata_json:kind ? {kind} : null}] as any)
 show()
 expect(await screen.findByRole('link', {name:label})).toHaveAttribute('href', href)
 if (label === 'Database Backups') expect(screen.queryByRole('link', {name:'View Maintenance'})).toBeNull()
})

test.each([
 ['backup_failed', 'Database Backups', '/settings?tab=system#backups'],
 ['database_integrity', 'Database Backups', '/settings?tab=system#backups'],
 ['disk_space_low', 'View Timelapses', '/timelapses'],
])('labels system alerts and opens the right page for %s', async (kind, label, href) => {
 vi.mocked(api.list).mockResolvedValue([{...row, alert_type:'system', metadata_json:{kind}}] as any)
 show()
 expect(await screen.findByRole('link', {name:label})).toHaveAttribute('href', href)
 expect(screen.getByRole('option', {name:'System alerts'})).toHaveValue('system')
 expect(screen.queryByRole('link', {name:'View Maintenance'})).toBeNull()
})

test.each([
 ['demand_short', null, 'View Demand', '/spools?view=demand'],
 [undefined, 17, 'View Spool', '/spools'],
])('links a spool alert to its source (%s)', async (kind, spool_id, label, path) => {
 vi.mocked(api.list).mockResolvedValue([{...row, alert_type:'spool_low', spool_id, metadata_json:{kind}}] as any)
 show()
 expect(await screen.findByRole('link', {name:String(label)})).toHaveAttribute('href', path)
})

test('confirmed deletion removes row and refreshes unread consumers',async()=>{
 const changed=vi.fn();window.addEventListener('odin:alerts-changed',changed)
 try {show();await screen.findByText(row.title);fireEvent.click(screen.getByRole('button',{name:'Delete alert'}));await waitFor(()=>expect(screen.queryByText(row.title)).toBeNull());expect(api.remove).toHaveBeenCalledWith(701);expect(changed).toHaveBeenCalledTimes(1)}
 finally {window.removeEventListener('odin:alerts-changed',changed)}
})
test('pending deletion retains row and prevents repeated submission',async()=>{
 let resolve:any;vi.mocked(api.remove).mockImplementation(()=>new Promise(done=>{resolve=done}));show();await screen.findByText(row.title);const button=screen.getByRole('button',{name:'Delete alert'});fireEvent.click(button);fireEvent.click(button);expect(button).toBeDisabled();expect(screen.getByText(row.title)).toBeTruthy();expect(api.remove).toHaveBeenCalledTimes(1);resolve({status:"ok",alert_id:701});await waitFor(()=>expect(screen.queryByText(row.title)).toBeNull())
})
test('failed deletion preserves row and allows explicit retry',async()=>{
 vi.mocked(api.remove).mockRejectedValue(new Error('Synthetic refusal'));const notify=vi.spyOn(toast,'error');show();await screen.findByText(row.title);fireEvent.click(screen.getByRole('button',{name:'Delete alert'}));await waitFor(()=>expect(notify).toHaveBeenCalledWith('Failed to delete alert'));expect(screen.getByText(row.title)).toBeTruthy();expect(screen.getByRole('button',{name:'Delete alert'})).not.toBeDisabled();notify.mockRestore()
})
test('viewer cannot see delete action',async()=>{
 vi.mocked(getCurrentUser).mockReturnValue({username:'Synthetic viewer',role:'viewer'});show();await screen.findByText(row.title);expect(screen.queryByRole('button',{name:'Delete alert'})).toBeNull()
})

test('unconfirmed server result preserves row',async()=>{
 vi.mocked(api.remove).mockResolvedValue(undefined as any);const notify=vi.spyOn(toast,'error');show();await screen.findByText(row.title);fireEvent.click(screen.getByRole('button',{name:'Delete alert'}));await waitFor(()=>expect(notify).toHaveBeenCalledWith('Failed to delete alert'));expect(screen.getByText(row.title)).toBeTruthy();notify.mockRestore()
})
test('late pre-delete list response cannot restore deleted row',async()=>{
  let resolve: (rows: Alert[]) => void
  show()
  await screen.findByText(row.title)
  fireEvent.click(screen.getByRole('button', { name: 'Info' }))
  await screen.findByText(row.title)
  vi.mocked(api.list).mockImplementationOnce(() => new Promise(done => { resolve = done }))
  changed()
  await waitFor(() => expect(resolve).toBeTruthy())
  fireEvent.click(screen.getByRole('button', { name: 'Delete alert' }))
  await waitFor(() => expect(screen.queryByText(row.title)).toBeNull())
  await act(async () => resolve([row] as Alert[]))
  await waitFor(() => expect(screen.queryByText('Loading alerts...')).toBeNull())
  expect(screen.queryByText(row.title)).toBeNull()
  expect(api.list).toHaveBeenCalledTimes(4)
})

test('delete finishing during a new filter request does not discard its rows',async()=>{
  let deleted: (receipt: { status: 'ok', alert_id: number }) => void
  let list: (rows: Alert[]) => void
  const warning = { ...row, id: 702, title: 'Synthetic warning', severity: 'warning' } as Alert
  vi.mocked(api.remove).mockImplementation(() => new Promise(done => { deleted = done }))
  show()
  await screen.findByText(row.title)
  fireEvent.click(screen.getByRole('button', { name: 'Delete alert' }))
  vi.mocked(api.list).mockImplementationOnce(() => new Promise(done => { list = done }))
    .mockResolvedValueOnce([{ ...warning, id: 703, title: 'New warning' }, warning])
  fireEvent.click(screen.getByRole('button', { name: 'Warning' }))
  await waitFor(() => expect(list).toBeTruthy())
  await act(async () => deleted({ status: 'ok', alert_id: 701 }))
  await act(async () => list([warning]))
  expect(await screen.findByText('Synthetic warning')).toBeTruthy()
  expect(await screen.findByText('New warning')).toBeVisible()
  expect(screen.queryByText(row.title)).toBeNull()
})


test('restart question alert opens the printer recovery question', async () => {
 vi.mocked(api.list).mockResolvedValue([{...row, printer_id:9, metadata_json:{restart_question_id:'a'.repeat(32)}}] as any)
 show()
 await screen.findByText(row.title)
 expect(screen.getByRole('link', {name:'Confirm print in Dispatch Recovery'})).toHaveAttribute('href','/printers/9#dispatch-recovery')
})

test('vision alert shows the resume receipt and follows pending printer state', async () => {
 const printer = {id:9, pending_control:{action:'pause', sent_at:new Date().toISOString(), deadline_at:new Date(Date.now()+30000).toISOString()}}
 vi.mocked(printers.list).mockResolvedValue([printer] as any)
 vi.mocked(api.list).mockResolvedValue([{...row, alert_type:'spaghetti_detected', printer_id:9}] as any)
 vi.mocked(fetchAPI).mockImplementation(async path => {
   if (path !== '/printers/9/resume') return {}
   printer.pending_control.action = 'resume'
   return {success:true, outcome:'pending', message:'Resume sent. The printer is reheating.'}
 })
 const notify = vi.spyOn(toast,'success')
 try {
   show()
   await screen.findByText('Pause sent, waiting for the printer')
   fireEvent.click(screen.getByRole('button',{name:/false alarm.*resume/i}))
   await waitFor(() => expect(notify).toHaveBeenCalledWith('Resume sent. The printer is reheating.'))
   expect(await screen.findByText('Resume sent, waiting for the printer')).toBeInTheDocument()
 } finally { notify.mockRestore() }
})

test('allows a vision alert resume after its pending deadline', async () => {
 vi.mocked(printers.list).mockResolvedValue([{id:9, pending_control:{action:'resume', deadline_at: new Date(0).toISOString()}}] as any)
 vi.mocked(api.list).mockResolvedValue([{...row, alert_type:'spaghetti_detected', printer_id:9}] as any)
 show()
 await waitFor(() => expect(printers.list).toHaveBeenCalled())
 expect(await screen.findByRole('button', {name:/false alarm.*resume/i})).toBeEnabled()
 expect(screen.queryByText('Resume sent, waiting for the printer')).toBeNull()
})

test.each(['classic', 'foundry', 'fjord'])('filters printer offline alerts in %s', async family => {
 document.documentElement.dataset.themeFamily = family
 try {
   show()
   await screen.findByText(row.title)
   const select = screen.getByRole('combobox', { name: 'Alert type' })
   expect(screen.getByRole('option', { name: 'Printer offline' })).toBeInTheDocument()
   fireEvent.change(select, {target: {value:'printer_offline'}})
   await waitFor(() => expect(api.list).toHaveBeenLastCalledWith({limit:25, offset:0, alert_type:'printer_offline'}))
 } finally {
   delete document.documentElement.dataset.themeFamily
 }
})

test('shows the last contact in the viewer’s time zone', async () => {
 const { formatDate } = await import('../../utils/shared')
 const seen = '2026-10-11T12:00:00+00:00'
 vi.mocked(api.list).mockResolvedValue([{...row, alert_type:'printer_offline', title:'North stopped reporting',
   message:'Last seen at 2026-10-11 12:00 UTC. The print may still be running. ODIN cannot see its progress.',
   metadata_json:{last_seen:seen, running:true}}] as any)
 show()
 expect(await screen.findByText(`Last seen at ${formatDate(seen)}. The print may still be running. ODIN cannot see its progress.`)).toBeVisible()
})

test.each([
  ['de', 'Bambu-Drucker melden sich nicht mehr', 'Innerhalb von 10 Minuten', 'Orion von 1.2 auf 1.3', 'Zuerst das Netzwerk'],
  ['ja', 'Bambuプリンターからの応答が途絶えました', '10分以内に', 'Orion（1.2から1.3へ）', 'まずネットワーク'],
] as const)('shows the group outage and firmware facts in %s', async (locale, title, time, firmware, advice) => {
  const { I18nProvider } = await import('../../contexts/I18nContext')
  const { loadLocale } = await import('../../i18n/translate')
  await loadLocale(locale)
  localStorage.setItem('odin-locale', locale)
  try {
    vi.mocked(api.list).mockResolvedValue([{ ...row, alert_type: 'printer_offline', metadata_json: {
      kind: 'group_outage', make: 'Bambu', printer_ids: [1, 2, 3], total: 6, minutes: 10,
      others: 'online', changed: 1, examples: [{ name: 'Orion', old: '1.2', new: '1.3' }],
    } }] as any)
    render(<QueryClientProvider client={new QueryClient()}><MemoryRouter><I18nProvider localOnly>
      <Alerts />
    </I18nProvider></MemoryRouter></QueryClientProvider>)
    expect(await screen.findByText(title)).toBeVisible()
    const message = screen.getByText(time, { exact: false })
    expect(message).toHaveTextContent(firmware)
    expect(message).toHaveTextContent(advice)
  } finally {
    localStorage.removeItem('odin-locale')
  }
})

test('400 unread across pages, dashboard filter and current conditions use server facts', async () => {
  vi.mocked(api.unreadCount).mockResolvedValueOnce({ unread_count: 400 })
  vi.mocked(api.list).mockResolvedValueOnce([
    { ...row, condition_active: false }, { ...row, id: 702, title: 'Other', condition_active: true },
  ] as any)
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter initialEntries={['/alerts?filter=current&alert_type=spool_low']}><Alerts /></MemoryRouter></QueryClientProvider>)
  expect(await screen.findByText('400 unread')).toBeVisible()
  expect(await screen.findByText('No longer the case')).toBeVisible()
  expect(screen.getByText('Still the case')).toBeVisible()
  expect(api.list).toHaveBeenCalledWith({ dashboard: true, current_only: true, alert_type: 'spool_low', limit: 25, offset: 0 })
  expect(api.markRead).not.toHaveBeenCalled()
})

test('empty alert history has no mark-all action or unread subtitle', async () => {
  vi.mocked(api.unreadCount).mockResolvedValueOnce({ unread_count: 0 })
  vi.mocked(api.list).mockResolvedValueOnce([])
  show()
  await screen.findByText(/no alerts/i)
  expect(screen.queryByText(/\d+ unread/i)).toBeNull()
  expect(screen.queryByRole('button', { name: /mark all/i })).toBeNull()
})

test.each(['current', 'dashboard', 'unread'])('refreshes an open %s link when alerts change elsewhere', async filter => {
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter initialEntries={['/alerts?filter=' + filter]}><Alerts /></MemoryRouter></QueryClientProvider>)
  await screen.findByText(row.title)
  vi.mocked(api.list).mockResolvedValueOnce([])
  act(() => window.dispatchEvent(new Event('odin:alerts-changed')))
  await screen.findByText(/no alerts/i)
  expect(api.list).toHaveBeenCalledTimes(2)
})

function historyRows(count: number): Alert[] {
  return Array.from({ length: count }, (_, i) => {
    const id = count - i
    return { ...row, id, title: 'History ' + id, created_at: '2026-10-11T12:00:00.000001' } as Alert
  })
}

function serveHistory(getRows: () => Alert[]) {
  vi.mocked(api.list).mockImplementation(async ({ before_id, limit, offset = 0 } = {}) =>
    getRows().filter(a => before_id == null || a.id < before_id).slice(offset, offset + limit!))
}

function changed() {
  act(() => { window.dispatchEvent(new Event('odin:alerts-changed')) })
}

function visibleHistory() {
  return screen.getAllByText(/^History \d+$/).map(el => el.textContent)
}

function showFilter(filter: string) {
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter initialEntries={['/alerts?filter=' + filter]}>
    <Alerts />
  </MemoryRouter></QueryClientProvider>)
}

test.each(['all', 'dashboard'])('%s retries a failed first load without showing an empty list', async filter => {
  vi.mocked(api.list).mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce(historyRows(1))
  showFilter(filter)
  expect(await screen.findByText('Alerts could not be loaded.')).toBeVisible()
  expect(screen.queryByText('No alerts to show')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
  expect(await screen.findByText('History 1')).toBeVisible()
  expect(screen.queryByText('Alerts could not be loaded.')).toBeNull()
})

test.each(['all', 'dashboard'])('%s keeps the first page and retries a failed Load more', async filter => {
  const rows = historyRows(26)
  vi.mocked(api.list).mockResolvedValueOnce(rows.slice(0, 25))
    .mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce(rows.slice(25))
  showFilter(filter)
  fireEvent.click(await screen.findByText('Load more...'))
  expect(await screen.findByRole('alert')).toHaveTextContent('More alerts could not be loaded. Try again.')
  expect(visibleHistory()).toEqual(rows.slice(0, 25).map(a => a.title))
  fireEvent.click(screen.getByRole('button', { name: 'Load more...' }))
  await screen.findByText('History 1')
  expect(visibleHistory()).toEqual(rows.map(a => a.title))
  expect(screen.queryByText('More alerts could not be loaded. Try again.')).toBeNull()
})

test('an offline first load shows the failure instead of an empty list and refetches on reconnect', async () => {
  const online = onlineManager.isOnline()
  onTestFinished(() => onlineManager.setOnline(online))
  onlineManager.setOnline(false)
  vi.mocked(api.list).mockRejectedValueOnce(new Error('offline'))
  show()
  expect(screen.queryByText('No alerts to show')).toBeNull()
  expect(await screen.findByText('Alerts could not be loaded.')).toBeVisible()
  expect(screen.queryByText('No alerts to show')).toBeNull()
  onlineManager.setOnline(true)
  expect(await screen.findByText(row.title)).toBeVisible()
})

test('an offline Load more shows the next page failure', async () => {
  const online = onlineManager.isOnline()
  onTestFinished(() => onlineManager.setOnline(online))
  vi.mocked(api.list).mockResolvedValueOnce(historyRows(25)).mockRejectedValueOnce(new Error('offline'))
  show()
  const more = await screen.findByText('Load more...')
  onlineManager.setOnline(false)
  fireEvent.click(more)
  expect(await screen.findByRole('alert')).toHaveTextContent('More alerts could not be loaded. Try again.')
})

test('retrying Load more clears the alert until another failure', async () => {
  let failRetry: (error: Error) => void
  vi.mocked(api.list).mockResolvedValueOnce(historyRows(25))
    .mockRejectedValueOnce(new Error('page failed'))
    .mockImplementationOnce(() => new Promise((_, reject) => { failRetry = reject }))
  show()
  fireEvent.click(await screen.findByText('Load more...'))
  const message = 'More alerts could not be loaded. Try again.'
  expect(await screen.findByRole('alert')).toHaveTextContent(message)
  fireEvent.click(screen.getByText('Load more...'))
  await waitFor(() => expect(screen.queryByText(message)).toBeNull())
  await act(async () => failRetry(new Error('retry failed')))
  expect(await screen.findByRole('alert')).toHaveTextContent(message)
})

test.each(['classic', 'foundry'])('only the load failure message is announced in %s', async family => {
  document.documentElement.dataset.themeFamily = family
  onTestFinished(() => { delete document.documentElement.dataset.themeFamily })
  vi.mocked(api.list).mockRejectedValueOnce(new Error('load failed'))
  show()
  const message = await screen.findByText('Alerts could not be loaded.')
  expect(screen.getByRole('alert')).toBe(message)
  expect(screen.getByRole('button', { name: 'Retry' }).closest('[role="alert"]')).toBeNull()
})

test('a successful empty retry shows only the empty state', async () => {
  vi.mocked(api.list).mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce([])
  show()
  fireEvent.click(await screen.findByRole('button', { name: 'Retry' }))
  expect(await screen.findByText('No alerts to show')).toBeVisible()
  expect(screen.queryByText(/alerts could not be loaded/i)).toBeNull()
  expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull()
})

test.each(['all', 'critical', 'warning', 'info', 'dismissed'])('live arrivals on %s retain the loaded rows', async tab => {
  let records = historyRows(28)
  serveHistory(() => records)
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter initialEntries={['/alerts?filter=' + tab]}>
    <Alerts />
  </MemoryRouter></QueryClientProvider>)
  fireEvent.click(await screen.findByText('Load more...'))
  await screen.findByText('History 1')
  records = historyRows(29)
  changed()
  await screen.findByText('History 29')
  expect(visibleHistory()).toEqual(records.map(a => a.title))
})

test('Load more follows the refreshed last row across arrivals without gaps or repeats', async () => {
  let records = historyRows(61)
  serveHistory(() => records)
  show()
  fireEvent.click(await screen.findByText('Load more...'))
  await screen.findByText('History 12')
  records = historyRows(64)
  changed()
  await screen.findByText('History 64')
  expect(visibleHistory()).toEqual(records.slice(0, 50).map(a => a.title))
  fireEvent.click(screen.getByText('Load more...'))
  await screen.findByText('History 1')
  expect(api.list).toHaveBeenLastCalledWith(expect.objectContaining({
    before_created_at: records[49].created_at, before_id: 15,
  }))
  expect(visibleHistory()).toEqual(records.map(a => a.title))
})

test('a repeated row across pages keeps its first occurrence', async () => {
  const records = historyRows(26)
  vi.mocked(api.list).mockResolvedValueOnce(records.slice(0, 25))
    .mockResolvedValueOnce([{ ...records[24], title: 'Duplicate' }, records[25]])
  show()
  fireEvent.click(await screen.findByText('Load more...'))
  await screen.findByText('History 1')
  expect(screen.queryByText('Duplicate')).toBeNull()
  expect(visibleHistory()).toEqual(records.map(a => a.title))
})

test('an event after returning to All preserves its pending Load more', async () => {
  const rows = historyRows(30)
  let finish: (rows: Alert[]) => void
  vi.mocked(api.list).mockResolvedValueOnce(rows.slice(0, 25))
    .mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    .mockResolvedValueOnce([row] as Alert[])
    .mockRejectedValueOnce(new Error('offline'))
  const client = show()
  fireEvent.click(await screen.findByText('Load more...'))
  fireEvent.click(screen.getByRole('button', { name: 'Warning' }))
  await screen.findByText(row.title)
  const all = client.getQueryCache().find({ queryKey: ['alerts', 'list', 'all'], exact: false })
  expect(all?.getObserversCount()).toBe(0)
  fireEvent.click(screen.getByRole('button', { name: 'All' }))
  await screen.findByText('History 30')
  expect(api.list).toHaveBeenCalledTimes(3)
  changed()
  expect(api.list).toHaveBeenCalledTimes(3)
  await act(async () => finish(rows.slice(25)))
  await screen.findByText('History 1')
  expect(api.list).toHaveBeenCalledTimes(4)
  expect(visibleHistory()).toEqual(rows.map(a => a.title))
})

test.each(['Warning', 'Warning then All'])('one All follow-up survives events on %s during its refetch', async sequence => {
  let finish: (rows: Alert[]) => void
  vi.mocked(api.list).mockResolvedValueOnce(historyRows(1))
    .mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    .mockResolvedValueOnce([row] as Alert[])
    .mockResolvedValueOnce([row] as Alert[])
    .mockResolvedValue(historyRows(3))
  show()
  await screen.findByText('History 1')
  changed()
  changed()
  fireEvent.click(screen.getByText('Warning'))
  await screen.findByText(row.title)
  await act(async () => changed())
  fireEvent.click(screen.getByText('All'))
  await screen.findByText('History 1')
  if (sequence === 'Warning then All') changed()
  expect(api.list).toHaveBeenCalledTimes(4)
  await act(async () => finish(historyRows(2)))
  expect(api.list).toHaveBeenCalledTimes(5)
  expect(await screen.findByText('History 3')).toBeVisible()
})

test.each(['Load more', 'event'])('All refreshes after paging across a Warning %s', async action => {
  const records = historyRows(30)
  let finishAll: (rows: Alert[]) => void
  let finishWarning: (rows: Alert[]) => void
  serveHistory(() => historyRows(31))
  vi.mocked(api.list).mockResolvedValueOnce(records.slice(0, 25))
    .mockImplementationOnce(() => new Promise(resolve => { finishAll = resolve }))
    .mockResolvedValueOnce(historyRows(25))
    .mockImplementationOnce(() => new Promise(resolve => { finishWarning = resolve }))
  show()
  fireEvent.click(await screen.findByText('Load more...'))
  if (action === 'Load more') changed()
  fireEvent.click(screen.getByText('Warning'))
  await screen.findByText('History 1')
  if (action === 'Load more') fireEvent.click(screen.getByText('Load more...'))
  else changed()
  fireEvent.click(screen.getByText('All'))
  await screen.findByText('History 30')
  expect(api.list).toHaveBeenCalledTimes(4)
  await act(async () => finishAll(records.slice(25)))
  expect(api.list).toHaveBeenCalledTimes(6)
  await screen.findByText('History 31')
  expect(visibleHistory()).toEqual(historyRows(31).map(a => a.title))
  await act(async () => finishWarning([]))
})

test('a queued All refresh runs when its page settles while Warning is visible', async () => {
  let finish: (rows: Alert[]) => void
  vi.mocked(api.list).mockResolvedValueOnce(historyRows(25))
    .mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    .mockResolvedValueOnce([row] as Alert[])
    .mockResolvedValueOnce(historyRows(1))
  show()
  fireEvent.click(await screen.findByText('Load more...'))
  changed()
  fireEvent.click(screen.getByText('Warning'))
  await screen.findByText(row.title)
  await act(async () => finish([]))
  expect(api.list).toHaveBeenLastCalledWith({ limit: 25, offset: 0 })
  expect(screen.getByText(row.title)).toBeVisible()
})

test('a burst during page two lets the refresh finish and queues one follow-up', async () => {
  let records = historyRows(26)
  serveHistory(() => records)
  show()
  fireEvent.click(await screen.findByText('Load more...'))
  await screen.findByText('History 1')
  let finish: (rows: Alert[]) => void
  const snapshot = historyRows(27)
  vi.mocked(api.list).mockResolvedValueOnce(snapshot.slice(0, 25))
    .mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  changed()
  await waitFor(() => expect(api.list).toHaveBeenCalledTimes(4))
  records = historyRows(28)
  changed()
  changed()
  changed()
  expect(api.list).toHaveBeenCalledTimes(4)
  await act(async () => finish(snapshot.slice(25)))
  await screen.findByText('History 28')
  expect(api.list).toHaveBeenCalledTimes(6)
  expect(visibleHistory()).toEqual(records.map(a => a.title))
})

test.each(['together', 'during refetch'])('two events %s leave the newest alert visible', async timing => {
  let finish: (rows: Alert[]) => void
  vi.mocked(api.list).mockResolvedValueOnce(historyRows(1))
    .mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    .mockResolvedValueOnce(historyRows(3))
  show()
  await screen.findByText('History 1')
  changed()
  if (timing === 'during refetch') await waitFor(() => expect(api.list).toHaveBeenCalledTimes(2))
  changed()
  expect(api.list).toHaveBeenCalledTimes(2)
  await act(async () => finish(historyRows(2)))
  await screen.findByText('History 3')
  expect(api.list).toHaveBeenCalledTimes(3)
  expect(visibleHistory()).toEqual(historyRows(3).map(a => a.title))
})

test('a failed refresh keeps the rows and the next event retries', async () => {
  vi.mocked(api.list).mockResolvedValueOnce(historyRows(1)).mockRejectedValueOnce(new Error('offline'))
    .mockResolvedValueOnce(historyRows(2))
  show()
  await screen.findByText('History 1')
  await act(async () => changed())
  expect(api.list).toHaveBeenCalledTimes(2)
  expect(screen.getByText('History 1')).toBeVisible()
  changed()
  expect(await screen.findByText('History 2')).toBeVisible()
})

test('marking read during Load more keeps the requested page and the read change', async () => {
  const records = historyRows(30)
  serveHistory(() => records)
  let finish: (rows: Alert[]) => void
  vi.mocked(api.markRead).mockImplementationOnce(async id => {
    records[0] = { ...records[0], id, is_read: true }
  })
  show()
  await screen.findByText('History 30')
  vi.mocked(api.list).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  fireEvent.click(screen.getByText('Load more...'))
  fireEvent.click(screen.getAllByTitle('Mark read')[0])
  await waitFor(() => expect(screen.getAllByTitle('Mark read')).toHaveLength(24))
  expect(api.list).toHaveBeenCalledTimes(2)
  await act(async () => finish(records.slice(25)))
  await waitFor(() => expect(api.list).toHaveBeenCalledTimes(4))
  await screen.findByText('History 1')
  expect(visibleHistory()).toEqual(records.map(a => a.title))
  expect(screen.getAllByTitle('Mark read')).toHaveLength(29)
})

test('changing tabs while marking read keeps only the new tab’s first page', async () => {
  let finish: () => void
  vi.mocked(api.markRead).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  const records = historyRows(45)
  const warnings = historyRows(90).map(a => ({ ...a, title: 'Warning ' + a.id }))
  vi.mocked(api.list).mockImplementation(async ({ severity, before_id, offset = 0 } = {}) =>
    (severity === 'warning' ? warnings : records).filter(a => !before_id || a.id < before_id).slice(offset, offset + 25))
  show()
  fireEvent.click(await screen.findByText('Load more...'))
  await screen.findByText('History 1')
  fireEvent.click(screen.getAllByTitle('Mark read')[0])
  fireEvent.click(screen.getByRole('button', { name: 'Warning' }))
  await screen.findByText('Warning 90')
  await act(async () => finish())
  await waitFor(() => expect(api.list).toHaveBeenCalledTimes(4))
  expect(screen.getAllByText(/^Warning \d+$/).map(el => el.textContent)).toEqual(warnings.slice(0, 25).map(a => a.title))
  expect(screen.queryByText(/^History /)).toBeNull()
})

test.each([25, 50, 100])('exactly %i alerts hide Load more after the empty page', async count => {
  const records = historyRows(count)
  serveHistory(() => records)
  show()
  for (let last = count - 24; last >= 1; last -= 25) {
    await screen.findByText('History ' + last)
    fireEvent.click(screen.getByText('Load more...'))
    expect(api.list).toHaveBeenLastCalledWith(expect.objectContaining({ before_id: last }))
  }
  await waitFor(() => expect(screen.queryByText('Load more...')).toBeNull())
  expect(visibleHistory()).toEqual(records.map(a => a.title))
})

test('an event during the first load replaces the pending snapshot', async () => {
  let finish: (rows: Alert[]) => void
  vi.mocked(api.list).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    .mockResolvedValueOnce(historyRows(2))
  show()
  changed()
  await act(async () => finish(historyRows(1)))
  await screen.findByText('History 2')
  expect(visibleHistory()).toEqual(['History 2', 'History 1'])
})

test('a loading tab shows no previous rows or live actions', async () => {
  vi.mocked(api.list).mockResolvedValueOnce([row] as Alert[]).mockImplementationOnce(() => new Promise(() => {}))
  show()
  await screen.findByText(row.title)
  fireEvent.click(screen.getByRole('button', { name: 'Warning' }))
  expect(screen.queryByText(row.title)).toBeNull()
  expect(screen.queryByTitle('Mark read')).toBeNull()
  expect(screen.getByText(/Loading alerts/)).toBeVisible()
})

test.each(['event', 'mutation on another tab'])('%s preserves Load more even if the refresh fails', async source => {
  let mark: () => void
  let finish: (rows: Alert[]) => void
  const records = historyRows(30)
  if (source !== 'event') vi.mocked(api.markRead).mockImplementationOnce(() => new Promise(resolve => { mark = resolve }))
  vi.mocked(api.list).mockResolvedValue(records.slice(0, 25))
  show()
  await screen.findByText('History 30')
  if (source !== 'event') {
    fireEvent.click(screen.getAllByTitle('Mark read')[0])
    fireEvent.click(screen.getByRole('button', { name: 'Warning' }))
    await waitFor(() => expect(api.list).toHaveBeenCalledTimes(2))
    await screen.findByText('History 30')
  }
  vi.mocked(api.list).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    .mockRejectedValueOnce(new Error('offline'))
  fireEvent.click(screen.getByText('Load more...'))
  const calls = vi.mocked(api.list).mock.calls.length
  await act(async () => source === 'event' ? changed() : mark())
  expect(api.list).toHaveBeenCalledTimes(calls)
  await act(async () => finish(records.slice(25)))
  await screen.findByText('History 1')
  await waitFor(() => expect(api.list).toHaveBeenCalledTimes(calls + 1))
  expect(visibleHistory()).toEqual(records.map(a => a.title))
  if (source !== 'event') expect(screen.getAllByTitle('Mark read')).toHaveLength(29)
})

test('a failed Load more and failed mutation refresh keep the real cursor available', async () => {
  let failPage: (error: Error) => void
  vi.mocked(api.markRead).mockResolvedValueOnce(undefined)
  serveHistory(() => historyRows(26))
  vi.mocked(api.list).mockResolvedValueOnce(historyRows(26).slice(0, 25))
    .mockImplementationOnce(() => new Promise((_, reject) => { failPage = reject }))
    .mockRejectedValueOnce(new Error('refresh failed'))
    .mockResolvedValueOnce(historyRows(1))
  show()
  fireEvent.click(await screen.findByText('Load more...'))
  await act(async () => { fireEvent.click(screen.getAllByTitle('Mark read')[0]) })
  await act(async () => failPage(new Error('page failed')))
  await waitFor(() => expect(api.list).toHaveBeenCalledTimes(3))
  await waitFor(() => expect(screen.getByText('Load more...').closest('button')).toBeEnabled())
  fireEvent.click(screen.getByText('Load more...'))
  await screen.findByText('History 1')
  expect(vi.mocked(api.list).mock.calls[3][0]?.before_id).toBe(2)
  // The failed refresh stays pending until the next page completion.
  await waitFor(() => expect(api.list).toHaveBeenCalledTimes(6))
})

test.each(['read', 'dismiss'])('%s updates cached lists by tab and user while offline', async action => {
  const client = new QueryClient()
  vi.mocked(getCurrentUser).mockReturnValue({ id: 7, username: 'op', role: 'operator' })
  const key = (tab: string, user = 7) => ['alerts', 'list', tab, 'print_complete', user]
  const data = { pages: [{ rows: [row] }], pageParams: [{}] }
  for (const tab of ['unread', 'info', 'dismissed']) client.setQueryData(key(tab), data)
  client.setQueryData(key('unread', 8), data)
  vi.mocked(api.list).mockResolvedValueOnce([row] as Alert[]).mockRejectedValueOnce(new Error('offline'))
  render(<QueryClientProvider client={client}><MemoryRouter><Alerts /></MemoryRouter></QueryClientProvider>)
  fireEvent.click(await screen.findByTitle(action === 'read' ? 'Mark read' : 'Dismiss'))
  await waitFor(() => expect(api.list).toHaveBeenCalledTimes(2))
  const rows = (tab: string, user?: number) => client.getQueryData<typeof data>(key(tab, user))?.pages[0].rows
  expect(rows('unread')).toEqual([])
  expect(rows('info')).toEqual(action === 'read' ? [{ ...row, is_read: true }] : [])
  expect(rows('dismissed')).toHaveLength(1)
  expect(rows('unread', 8)).toEqual([row])
})

test('the paused print link requests only current pause alerts', async () => {
  vi.mocked(api.list).mockResolvedValueOnce([{ ...row, alert_type: 'print_paused', condition_active: true }] as any)
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter initialEntries={['/alerts?filter=current&alert_type=print_paused']}>
    <Alerts />
  </MemoryRouter></QueryClientProvider>)
  expect(await screen.findByText('Still the case')).toBeVisible()
  expect(api.list).toHaveBeenCalledWith({ dashboard: true, current_only: true, alert_type: 'print_paused', limit: 25, offset: 0 })
})
