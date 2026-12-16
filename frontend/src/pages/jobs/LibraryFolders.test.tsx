import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, expect, it, vi } from 'vitest'
import Settings from '../../components/admin/LibraryFolders'
import Upload from './Upload'
import fixture from '../../test-fixtures/cert-C-upload-wire.json'

const state = vi.hoisted(() => ({ tier: 'enterprise', group_id: null as number | null, controlled: true }))
vi.mock('../../permissions', () => ({ getCurrentUser: () => ({ role: 'admin', ...state }), canDo: () => true }))
vi.mock('../../LicenseContext', () => ({ useLicense: () => ({ tier: state.tier, hasFeature: () => state.controlled }) }))
vi.mock('../../api', () => ({
  filaments: { combined: async () => [] }, printFiles: { list: async () => [] },
  getApprovalSetting: async () => ({ require_job_approval: false }), printers: { list: async () => [] },
  models: { update: vi.fn(), listWithPricing: async () => [] },
}))
vi.mock('../../components/shared/ControlledPart', () => ({ default: () => null }))
const source = { id: 7, name: 'Tools', relpath: '', org_id: null, excludes: [], online: true }
const button = 'Choose from a library folder'
const file = { name: 'Part.3mf', path: 'Part.3mf', size: 1024, mtime_ns: 1700000000000000000 }
function mount(view: React.ReactNode, data: unknown = { configured: true, folders: [source] },
  browse: (url: string) => Promise<Response> = async () => Response.json({ entries: [], total: 0 }),
  add = async () => Response.json(fixture.upload)) {
  const fetch = vi.fn(async (url: string, init: RequestInit = {}) => {
    if (url.includes('/browse')) return browse(url)
    if (url.endsWith('/files')) return add()
    if (url.endsWith('/orgs')) return Response.json([{ id: 11, name: 'Studio' }])
    if (init.method) return Response.json({ status: 'ok' })
    return Response.json(data)
  })
  vi.stubGlobal('fetch', fetch)
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter>{view}</MemoryRouter></QueryClientProvider>)
  return fetch
}
afterEach(() => { cleanup(); vi.unstubAllGlobals(); state.tier = 'enterprise'; state.group_id = null; state.controlled = true })

it('hides both surfaces on Education', () => {
  state.tier = 'education'
  expect(mount(<><Settings /><Upload /></>)).not.toHaveBeenCalled()
  expect(screen.queryByText(button)).toBeNull()
})
it('shows just the guide for an unconfigured mount and hides the chooser', async () => {
  mount(<><Settings /><Upload /></>, { configured: false, folders: [] })
  expect(await screen.findByText(/No library folder is mounted/)).toBeInTheDocument()
  expect(screen.getByRole('link', { name: /See the guide/ })).toBeInTheDocument()
  expect(screen.queryByText(button)).toBeNull()
  expect(screen.queryByText('Add folder')).toBeNull()
})
it('hides settings from an organization admin', () => {
  state.group_id = 11
  expect(mount(<Settings />)).not.toHaveBeenCalled()
})
it('creates, edits and confirms removal, with warnings and organization choices', async () => {
  const fetch = mount(<Settings />, { configured: true, folders: [
    { ...source, warning: 'This folder is writable. Mount it read-only.' }, { ...source, id: 8, name: 'Spare', online: false },
  ] })
  expect(await screen.findByText(/writable/)).toBeInTheDocument()
  expect(screen.getByText(/Offline/)).toBeInTheDocument()
  fireEvent.click(screen.getByText('Add folder'))
  fireEvent.change(screen.getByLabelText('Folder name'), { target: { value: 'Fixtures' } })
  fireEvent.change(screen.getByRole('combobox', { name: 'Organization' }), { target: { value: '11' } })
  fireEvent.click(screen.getByText('Save folder'))
  await waitFor(() => expect(fetch).toHaveBeenCalledWith('/api/library/folders',
    expect.objectContaining({ method: 'POST', body: expect.stringContaining('"org_id":11') })))
  fireEvent.click(await screen.findByRole('button', { name: 'Edit Tools' }))
  fireEvent.click(screen.getByText('Save folder'))
  await waitFor(() => expect(fetch).toHaveBeenCalledWith('/api/library/folders/7', expect.objectContaining({ method: 'PATCH' })))
  fireEvent.click(await screen.findByRole('button', { name: 'Remove Tools' }))
  expect(screen.getByRole('alertdialog', { name: 'Remove folder?' })).toBeInTheDocument()
  fireEvent.click(screen.getByText('Remove folder'))
  await waitFor(() => expect(fetch).toHaveBeenCalledWith('/api/library/folders/7', expect.objectContaining({ method: 'DELETE' })))
})
it('shows loading, empty, offline and retry states', async () => {
  let finish!: (response: Response) => void
  const browse = vi.fn().mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    .mockResolvedValueOnce(Response.json({ entries: [], total: 0 }))
  mount(<Upload />, { configured: true, folders: [source, { ...source, id: 8, name: 'Spare', online: false }] }, browse)
  fireEvent.click(await screen.findByText(button))
  expect(screen.getByText('Loading folder…')).toBeInTheDocument()
  finish(Response.json({ detail: 'The folder did not answer in time.' }, { status: 504 }))
  fireEvent.click(await screen.findByText('Try again'))
  expect(await screen.findByText(/No folders or supported files/)).toBeInTheDocument()
  fireEvent.change(screen.getByRole('combobox', { name: 'Library folder' }), { target: { value: '8' } })
  expect(screen.getByText('Offline. Check the mount.')).toBeInTheDocument()
  fireEvent.keyDown(document, { key: 'Escape' })
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
})
it('navigates pages and folders, shows change states and displays the normal upload result', async () => {
  const fetch = mount(<Upload />, undefined, async url => Response.json(url.includes('path=Parts') ? {
    entries: [{ ...file, path: 'Parts/Part.3mf', library: { state: 'changed' } }], total: 1,
  } : { entries: [{ name: 'Parts', folder: true, path: 'Parts' }, { ...file, library: { state: 'same' } }],
    truncated: true, total: 201 }))
  fireEvent.click(await screen.findByText(button))
  expect(await screen.findByText('In library')).toBeInTheDocument()
  expect(screen.getByText(/10,000/)).toBeInTheDocument()
  expect(screen.getByText('Files you add are not marked controlled.')).toBeInTheDocument()
  fireEvent.click(screen.getByText('Next'))
  await waitFor(() => expect(fetch.mock.calls.some(([url]) => url.includes('page=2'))).toBe(true))
  fireEvent.click(await screen.findByText('Parts'))
  expect(await screen.findByText('Changed since you added it')).toBeInTheDocument()
  expect(screen.getByRole('navigation', { name: 'Folder path' })).toHaveTextContent('Parts')
  fireEvent.click(screen.getByRole('button', { name: 'Add Part.3mf' }))
  expect(await screen.findByText('Objects on Plate')).toBeInTheDocument()
  expect(fetch).toHaveBeenCalledWith('/api/library/folders/7/files', expect.objectContaining({ body: '{"path":"Parts/Part.3mf"}' }))
})
it('keeps the chooser open on add failure', async () => {
  mount(<Upload />, undefined, async () => Response.json({ entries: [file], total: 1 }),
    async () => Response.json({ detail: 'This file changed while ODIN was reading it. Try again.' }, { status: 409 }))
  fireEvent.click(await screen.findByText(button))
  fireEvent.click(await screen.findByRole('button', { name: 'Add Part.3mf' }))
  expect(await screen.findByRole('alert')).toHaveTextContent(/changed while/)
  expect(screen.getByRole('dialog')).toBeInTheDocument()
})

it('mentions controlled parts only where the feature is on', async () => {
  state.controlled = false
  mount(<Upload />, undefined, async () => Response.json({ entries: [file], total: 1 }))
  fireEvent.click(await screen.findByText(button))
  expect(await screen.findByText(/^1 KB/)).toBeInTheDocument()
  expect(screen.queryByText(/marked controlled/)).toBeNull()
})
it('shows no picker until there are sources', async () => {
  mount(<><Settings /><Upload /></>, { configured: true, folders: [] })
  expect(await screen.findByText('No folders added yet.')).toBeInTheDocument()
  expect(screen.queryByText(button)).toBeNull()
})
it('retries a failed folder check', async () => {
  const fetch = vi.fn().mockResolvedValueOnce(Response.json({ detail: 'Unavailable' }, { status: 504 }))
    .mockResolvedValueOnce(Response.json({ configured: true, folders: [source] }))
  vi.stubGlobal('fetch', fetch)
  render(<QueryClientProvider client={new QueryClient()}><MemoryRouter><Upload /></MemoryRouter></QueryClientProvider>)
  fireEvent.click(await screen.findByText('Try again'))
  expect(await screen.findByText(button)).toBeInTheDocument()
})
