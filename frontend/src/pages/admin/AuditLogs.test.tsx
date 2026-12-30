import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import AuditLogs from './AuditLogs'
import { MemoryRouter } from 'react-router-dom'

const api = vi.hoisted(() => ({ list: vi.fn(), exportCsv: vi.fn(), error: vi.fn(), printers: vi.fn(async () => [] as { id: number; name: string }[]) }))
vi.mock('../../api', () => ({ auditLogs: { list: api.list, exportCsv: api.exportCsv }, auth: { me: vi.fn() }, printers: { list: api.printers } }))
vi.mock('react-hot-toast', () => ({ default: { error: api.error } }))
// Audit CSV export is an Enterprise entitlement; the export tests run with an Enterprise license.
const lic = vi.hoisted(() => ({ features: ['audit_export'] as string[] }))
vi.mock('../../LicenseContext', () => ({ useLicense: () => ({ hasFeature: (f: string) => lic.features.includes(f) }) }))
const row = { id: 1, timestamp: '2026-10-13T12:00:00', username: null, action: 'create', entity_type: 'job', entity_id: 0, details: null, ip_address: null }
function show(principal = { id: 3, role: 'admin', group_id: null }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  client.setQueryData(['auth', 'me'], principal)
  render(<QueryClientProvider client={client}><MemoryRouter><AuditLogs /></MemoryRouter></QueryClientProvider>)
  return client
}
beforeEach(() => {
  vi.clearAllMocks()
  lic.features = ['audit_export']
  api.list.mockResolvedValue({ logs: [row], total: 1, limit: 50, offset: 0 })
  api.exportCsv.mockResolvedValue('ID,Action\n1,create\n')
  api.printers.mockResolvedValue([])
  class OwnedURL extends URL {
    static createObjectURL = vi.fn(() => 'blob:owned-audit')
    static revokeObjectURL = vi.fn()
  }
  vi.stubGlobal('URL', OwnedURL)
})
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks() })

test('server search shows a match outside the initially loaded page', async () => {
  api.list.mockImplementation(async params => params.q ? { logs: [{ ...row, id: 999, action: 'old target' }], total: 1 } : { logs: [row], total: 60 })
  show()
  await screen.findByText('create')
  fireEvent.change(screen.getByPlaceholderText('Search logs...'), { target: { value: 'old target' } })
  await screen.findByText('old target')
  expect(api.list).toHaveBeenLastCalledWith(expect.objectContaining({ q: 'old target', offset: 0 }))
  expect(screen.queryByText('create')).not.toBeInTheDocument()
})

test('unknown actor is explicit and entity zero remains visible', async () => {
  show()
  await screen.findByText('create')
  expect(screen.getAllByRole('row')[1].children[1]).toHaveTextContent('No user recorded')
  expect(screen.getByText('0')).toBeVisible()
})

const noUserNote = `"No user recorded" means the record was made before ODIN tracked what wrote it, ODIN does not label this kind of record, or the user’s account data was erased.`

test.each([false, true])('writer labels and raw details on compact layout %s', async compact => {
  vi.stubGlobal('matchMedia', (q: string) => ({ matches: compact && q === '(max-width: 639px)' }))
  api.list.mockResolvedValue({ logs: [
    { ...row, details: { _writer: 'system', count: 2 } },
    { ...row, id: 2, details: { _writer: 'server_tool' } },
    { ...row, id: 3, action: 'auth.login_failed', details: { _writer: 'anonymous', username: 'pat' } },
    { ...row, id: 4, username: 'Ada', details: { _writer: 'system', name: 'Part' } },
  ], total: 4 })
  show()
  expect(await screen.findByText('ODIN')).toBeVisible()
  for (const label of ['Server tool', 'Not signed in', 'Ada']) expect(screen.getByText(label)).toBeVisible()
  expect(screen.queryByText(noUserNote)).not.toBeInTheDocument()
  expect(screen.queryByText(/_writer/)).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Unknown' }))
  expect(screen.getByText(/_writer/)).toHaveTextContent('"_writer": "server_tool"')
  fireEvent.click(screen.getByRole('button', { name: '{"count":2}' }))
  expect(screen.getByText(/_writer/)).toHaveTextContent('"_writer": "system"')
})

test('an unrecognized writer falls back to the missing user explanation', async () => {
  api.list.mockResolvedValue({ logs: [{ ...row, details: { _writer: 'other' } }], total: 1 })
  show()
  expect(await screen.findByText('No user recorded')).toBeVisible()
  expect(screen.getByText(noUserNote)).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: 'Unknown' }))
  expect(screen.getByText(/_writer/)).toHaveTextContent('"_writer": "other"')
})

test('the table explains missing users once and clears the note on a page with only named users and the service key', async () => {
  api.list.mockImplementation(async ({ offset }) => ({
    logs: offset === 0 ? [row, { ...row, id: 2 }] : [
      { ...row, id: 51, username: 'Ada' },
      { ...row, id: 52, auth_kind: 'legacy_global_api_key' },
    ],
    total: 52,
  }))
  show()
  await screen.findAllByText('create')
  expect(screen.getAllByRole('row')[1].children[1]).toHaveTextContent('No user recorded')
  expect(screen.getByText(noUserNote)).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: 'Next' }))
  expect(await screen.findByText('Ada')).toBeVisible()
  expect(screen.getByText('Service API key')).toBeVisible()
  expect(screen.queryByText(noUserNote)).not.toBeInTheDocument()
})

test('both compact card layouts label the User field and share one explanation', async () => {
  vi.stubGlobal('matchMedia', (q: string) => ({ matches: q === '(max-width: 639px)' }))
  api.list.mockResolvedValue({ logs: [row, { ...row, id: 2, action: 'printer.created', entity_type: 'printer', details: { name: 'X1C' } }], total: 2 })
  show()
  const cards = await screen.findAllByTestId('row-card')
  expect(cards).toHaveLength(2)
  expect(within(cards[1]).getByText('Someone added printer X1C')).toBeVisible()
  for (const card of cards) {
    expect(within(card).getByText('User').nextElementSibling).toHaveTextContent('No user recorded')
  }
  expect(screen.getByText(noUserNote)).toBeVisible()
})

test('a missing IP stays Unknown when no user was recorded', async () => {
  show()
  const cells = within(await screen.findByRole('row', { name: /create/ })).getAllByRole('cell')
  expect(cells[1]).toHaveTextContent('No user recorded')
  expect(cells[cells.length - 1]).toHaveTextContent('Unknown')
})

test('failed history fetch is visible and Retry refetches', async () => {
  api.list.mockRejectedValueOnce(new Error('Owned refusal')).mockResolvedValue({ logs: [row], total: 1 })
  show()
  await screen.findByRole('alert')
  fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
  await screen.findByText('create')
  expect(api.list).toHaveBeenCalledTimes(2)
})

test('export denial never creates a download', async () => {
  api.exportCsv.mockRejectedValueOnce(new Error('Owned 403'))
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  show()
  await screen.findByText('create')
  fireEvent.click(screen.getByRole('button', { name: 'Export CSV' }))
  await waitFor(() => expect(api.error).toHaveBeenCalled())
  expect(URL.createObjectURL).not.toHaveBeenCalled()
  expect(click).not.toHaveBeenCalled()
})

test('export sends all visible filters and rejects a duplicate click', async () => {
  let resolve!: (value: string) => void
  api.exportCsv.mockReturnValue(new Promise<string>(r => { resolve = r }))
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  show()
  await screen.findByText('create')
  fireEvent.change(screen.getByPlaceholderText('Search logs...'), { target: { value: 'owned_%' } })
  const button = screen.getByRole('button', { name: 'Export CSV' })
  fireEvent.click(button); fireEvent.click(button)
  expect(api.exportCsv).toHaveBeenCalledTimes(1)
  expect(api.exportCsv).toHaveBeenCalledWith(expect.objectContaining({ q: 'owned_%' }), expect.any(Function))
  await act(async () => resolve('ID,Action\n1,create\n'))
  expect(click).toHaveBeenCalledTimes(1)
  expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:owned-audit')
})

test('account switch cancels an outstanding CSV download', async () => {
  let resolve!: (value: string) => void
  api.exportCsv.mockReturnValue(new Promise<string>(r => { resolve = r }))
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  const client = show()
  await screen.findByText('create')
  fireEvent.click(screen.getByRole('button', { name: 'Export CSV' }))
  await act(async () => { client.setQueryData(['auth', 'me'], { id: 4, role: 'viewer', group_id: 1 }) })
  await screen.findByRole('alert')
  await act(async () => resolve('ID,Action\n1,create\n'))
  expect(click).not.toHaveBeenCalled()
  expect(URL.createObjectURL).not.toHaveBeenCalled()
  expect(screen.queryByText('create')).not.toBeInTheDocument()
})


test('recorded human actor and service key remain distinct from historical unknown', async () => {
  api.list.mockResolvedValue({ logs: [
    { ...row, id: 1, username: 'Recorded human', user_id: 3, auth_kind: 'bearer_jwt' },
    { ...row, id: 2, username: null, auth_kind: 'legacy_global_api_key' },
    { ...row, id: 3, username: null, auth_kind: null },
  ], total: 3 })
  show()
  expect(await screen.findByText('Recorded human')).toBeVisible()
  expect(screen.getByText('Service API key')).toBeVisible()
  expect(screen.getAllByRole('row')[3].children[1]).toHaveTextContent('No user recorded')
})


test.each([0, false])('preserves recorded scalar details %s and discloses the CSV limit', async details => {
  api.list.mockResolvedValue({ logs: [{ ...row, details }], total: 1 })
  show()
  await screen.findByText('create')
  expect(screen.getByRole('button', { name: JSON.stringify(details) })).toBeVisible()
  expect(screen.getByText('CSV export includes up to 5,000 matching entries.')).toBeVisible()
})

test('below Enterprise the audit log is viewable and no export control is shown', async () => {
  lic.features = []
  show()
  await screen.findByText('create')
  expect(screen.queryByRole('button', { name: /Export CSV/ })).not.toBeInTheDocument()
  expect(screen.queryByText(/CSV export includes/)).not.toBeInTheDocument()
  expect(api.exportCsv).not.toHaveBeenCalled()
})

test('with the audit_export feature the export control is shown and enabled', async () => {
  show()
  await screen.findByText('create')
  expect(screen.getByRole('button', { name: 'Export CSV' })).toBeEnabled()
})

test('a known action reads as one sentence, with the raw action and details behind a disclosure', async () => {
  api.printers.mockResolvedValue([{ id: 3, name: 'Test X1C' }])
  api.list.mockResolvedValue({ logs: [{ ...row, id: 7, username: 'newowner', action: 'job.dispatched', entity_id: 1, details: { printer_id: 3 } }], total: 1 })
  show()
  expect(await screen.findByText('newowner sent job 1 to Test X1C')).toBeVisible()
  expect(screen.queryByText('job.dispatched')).not.toBeInTheDocument()
  expect(screen.queryByTestId('audit-raw')).not.toBeInTheDocument()
  const disclosure = screen.getByRole('button', { name: 'Raw record' })
  expect(disclosure).toHaveAttribute('aria-expanded', 'false')
  fireEvent.click(disclosure)
  const raw = JSON.parse(screen.getByTestId('audit-raw').textContent!)
  expect(raw).toEqual({ action: 'job.dispatched', entity_type: 'job', entity_id: 1, details: { printer_id: 3 } })
  fireEvent.click(screen.getByRole('button', { name: 'Hide raw record' }))
  expect(screen.queryByTestId('audit-raw')).not.toBeInTheDocument()
})

test('a printer whose name is not available is named by its number', async () => {
  api.printers.mockRejectedValue(new Error('Owned refusal'))
  api.list.mockResolvedValue({ logs: [{ ...row, username: 'newowner', action: 'job.dispatched', entity_id: 1, details: { printer_id: 3 } }], total: 1 })
  show()
  expect(await screen.findByText('newowner sent job 1 to printer 3')).toBeVisible()
})

test('an action without a sentence keeps the raw action, type, id and details', async () => {
  api.list.mockResolvedValue({ logs: [{ ...row, action: 'square.stock_baseline', entity_type: 'product', entity_id: 4, details: { name: 'Owned widget' } }], total: 1 })
  show()
  expect(await screen.findByText('square.stock_baseline')).toBeVisible()
  expect(screen.getByText('product')).toBeVisible()
  expect(screen.getByRole('button', { name: 'Owned widget' })).toBeVisible()
  expect(screen.queryByRole('button', { name: 'Raw record' })).not.toBeInTheDocument()
})


test.each([true, false])('shows the truncation notice only for a truncated export (%s)', async truncated => {
  api.exportCsv.mockImplementation(async (_params, onResponse) => {
    onResponse(new Response('', { headers: { 'X-ODIN-Export-Truncated': String(truncated), 'X-ODIN-Export-Row-Limit': '5000' } }))
    return 'ID,Action\n1,create\n'
  })
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  show()
  await screen.findByText('create')
  fireEvent.click(screen.getByRole('button', { name: 'Export CSV' }))
  await waitFor(() => expect(URL.createObjectURL).toHaveBeenCalled())
  if (truncated) expect(screen.getByRole('status')).toHaveTextContent('This export was truncated at 5,000 entries. Narrow the dates to get the rest.')
  else expect(screen.queryByRole('status')).not.toBeInTheDocument()
})
