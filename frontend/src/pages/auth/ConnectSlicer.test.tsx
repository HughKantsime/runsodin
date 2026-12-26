import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { apiTokens, education, printers } from '../../api'
import { useLicense } from '../../LicenseContext'
import { canDo } from '../../permissions'
import type { ApiToken, User } from '../../types'
import Account from './Account'
import APITokenManager from '../../components/auth/APITokenManager'
import { connectionFile, setupSteps, verifiedDownloads } from './slicerConnection'

vi.mock('../../components/auth/MFASetup', () => ({ default: () => null }))
vi.mock('../../components/auth/SessionManager', () => ({ default: () => null }))
vi.mock('../../permissions', () => ({ getCurrentUser: () => ({ role: 'viewer' }), canDo: vi.fn() }))
vi.mock('../../LicenseContext', () => ({ useLicense: vi.fn() }))
vi.mock('../../api', () => ({ apiTokens: { create: vi.fn(), list: vi.fn(), revoke: vi.fn() },
  education: { capabilities: vi.fn(), listCenters: vi.fn() }, printers: { list: vi.fn(), get: vi.fn() } }))

const viewer = { id: 5, role: 'viewer', group_id: 2, username: 'Student' } as User
const sampleValue = 'example-key-for-a-test'
let rows: ApiToken[]
function open(path = '/account?tab=slicer') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  client.setQueryData(['auth', 'me'], viewer)
  return render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[path]}><Account /></MemoryRouter></QueryClientProvider>)
}
function select(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } })
}
const create = () => fireEvent.click(screen.getByRole('button', { name: 'Create slicer key' }))

beforeEach(() => {
  vi.resetAllMocks()
  vi.stubEnv('BASE_URL', '/farm/')
  rows = []
  window.history.replaceState({}, '', '/unrelated/settings?tab=slicer')
  vi.mocked(canDo).mockReturnValue(true)
  vi.mocked(useLicense).mockReturnValue({ tier: 'education', valid: true, hasFeature: () => false } as any)
  vi.mocked(printers.list).mockResolvedValue([{ id: 7, name: 'Workshop' }] as any)
  vi.mocked(education.capabilities).mockResolvedValue({ education_enabled: true, student: true, student_cost_center_ids: [3] } as any)
  vi.mocked(education.listCenters).mockImplementation(async ({ cursor } = {}) => cursor
    ? { items: [{ id: 3, name: 'Robotics', active: true }], next_cursor: null } as any
    : { items: [{ id: 4, name: 'Other class', active: true }], next_cursor: 'next' } as any)
  vi.mocked(apiTokens.create).mockImplementation(async data => {
    const row = { ...data, id: 9, prefix: 'example', scopes: data.scopes!, created_at: '', last_used_at: null, expires_at: null }
    rows.push(row)
    return { ...row, token: sampleValue }
  })
  vi.mocked(apiTokens.list).mockImplementation(async () => [...rows])
})
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.unstubAllEnvs(); vi.restoreAllMocks(); window.history.replaceState({}, '', '/') })

it('creates a personal library key, copies it once and revokes it from Account', async () => {
  const copy = vi.fn().mockResolvedValue(undefined)
  vi.stubGlobal('navigator', Object.assign(Object.create(navigator), { clipboard: { writeText: copy } }))
  vi.spyOn(window, 'confirm').mockReturnValue(true)
  open('/account')
  const connect = screen.getByRole('link', { name: 'Connect a slicer' })
  expect(connect).toHaveClass('phone-link')
  fireEvent.click(connect)
  create()
  expect(await screen.findByText(sampleValue)).toBeVisible()
  expect(apiTokens.create).toHaveBeenCalledExactlyOnceWith({ name: 'OrcaSlicer', scopes: ['submit:slicer'], arrival: 'library' })
  expect(screen.getByText(window.location.origin + '/farm/slicer')).toBeVisible()
  expect(screen.queryByText(/connection file contains your API key/)).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Copy key' }))
  await screen.findByText('Key copied.')
  expect(copy).toHaveBeenCalledExactlyOnceWith(sampleValue)
  fireEvent.click(screen.getByRole('link', { name: 'Done' }))
  expect(await screen.findByText('Save to library')).toBeVisible()
  expect(screen.queryByText(sampleValue)).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Revoke token OrcaSlicer' }))
  await waitFor(() => expect(screen.queryByText('OrcaSlicer')).toBeNull())
  expect(apiTokens.revoke).toHaveBeenCalledExactlyOnceWith(9)
  fireEvent.click(screen.getByRole('link', { name: 'Connect a slicer' }))
  expect(screen.queryByText(sampleValue)).toBeNull()
  expect(apiTokens.create).toHaveBeenCalledTimes(1)
})

it('resolves a relative Vite base at the deployed Account address', async () => {
  vi.stubEnv('BASE_URL', './')
  window.history.replaceState({}, '', '/school/farm/account?tab=slicer')
  open()
  create()
  await screen.findByText(sampleValue)
  expect(screen.getByText(window.location.origin + '/school/farm/slicer')).toBeVisible()
})

it.each([true, false])('creates a queue key with a pinned printer = %s', async pinned => {
  open()
  select('When a file arrives', 'queue')
  await screen.findByRole('option', { name: 'Workshop' })
  if (pinned) select('Printer (optional)', '7')
  create()
  await screen.findByText(sampleValue)
  expect(apiTokens.create).toHaveBeenCalledExactlyOnceWith({ name: 'OrcaSlicer', arrival: 'queue',
    scopes: ['submit:slicer'], ...(pinned && { printer_id: 7 }) })
  fireEvent.click(screen.getByRole('link', { name: 'Done' }))
  expect(await screen.findByText(pinned ? 'Print queue · Workshop' : 'Print queue · Any printer')).toBeVisible()
})

it('creates an Education key only for a selected student cost center', async () => {
  open()
  await screen.findByRole('option', { name: 'Send to teacher for review' })
  select('When a file arrives', 'education')
  expect(screen.getByRole('button', { name: 'Create slicer key' })).toBeDisabled()
  await screen.findByRole('option', { name: 'Robotics' })
  expect(screen.queryByRole('option', { name: 'Other class' })).toBeNull()
  select('Cost center', '3')
  create()
  await screen.findByText(sampleValue)
  expect(apiTokens.create).toHaveBeenCalledExactlyOnceWith({ name: 'OrcaSlicer', arrival: 'education',
    scopes: ['submit:slicer'], cost_center_id: 3 })
  fireEvent.click(screen.getByRole('link', { name: 'Done' }))
  expect(await screen.findByText('Teacher review · Robotics')).toBeVisible()
})

it.each(Object.keys(verifiedDownloads))('%s has paste instructions and no unverified download', async slicer => {
  open()
  select('Slicer', slicer)
  create()
  await screen.findByText(sampleValue)
  expect(screen.getByText(new RegExp('not yet verified in ' + slicer))).toBeVisible()
  expect(screen.getByText(/click Test/i)).toBeVisible()
  expect(screen.queryByRole('button', { name: /download/i })).toBeNull()
  expect(screen.queryByLabelText('Installed printer preset name')).toBeNull()
  expect(screen.queryByText(/connection file contains your API key/)).toBeNull()
})

it('builds a verified download locally from the new key and the chosen parent', async () => {
  vi.spyOn(verifiedDownloads, 'OrcaSlicer', 'get').mockReturnValue(true)
  const createURL = vi.fn().mockReturnValue('blob:example')
  const releaseURL = vi.fn()
  vi.stubGlobal('URL', class extends URL {
    static createObjectURL = createURL
    static revokeObjectURL = releaseURL
  })
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  const network = vi.fn()
  vi.stubGlobal('fetch', network)
  open()
  create()
  const download = await screen.findByRole('button', { name: 'Download connection file' })
  expect(screen.getByText(/connection file contains your API key/)).toBeVisible()
  expect(download).toBeDisabled()
  fireEvent.change(screen.getByLabelText('Installed printer preset name'), { target: { value: 'Installed parent' } })
  fireEvent.click(download)
  const blob: Blob = createURL.mock.calls[0][0]
  const reader = new FileReader()
  const loaded = new Promise(resolve => { reader.onload = () => resolve(reader.result) })
  reader.readAsText(blob)
  expect(JSON.parse(String(await loaded))).toMatchObject({ inherits: 'Installed parent', printhost_apikey: sampleValue })
  expect(click).toHaveBeenCalledTimes(1)
  await waitFor(() => expect(releaseURL).toHaveBeenCalledWith('blob:example'))
  expect(network).not.toHaveBeenCalled()
  expect(apiTokens.create).toHaveBeenCalledTimes(1)
})

it('explains the Cura upload alternative without offering an unusable key', () => {
  open()
  select('Slicer', 'Cura')
  expect(screen.getByText(/OctoPrint Connection plugin needs a connection check/)).toBeVisible()
  expect(screen.getByText(/Save to Disk/)).toBeVisible()
  expect(screen.queryByRole('button', { name: 'Create slicer key' })).toBeNull()
})

it('honors upload, queue and Education eligibility independently of the viewer role', () => {
  vi.mocked(canDo).mockImplementation(action => action === 'upload.upload')
  vi.mocked(useLicense).mockReturnValue({ valid: true, tier: 'enterprise' } as any)
  const view = open()
  expect(screen.queryByRole('option', { name: /queue|teacher/i })).toBeNull()
  expect(education.capabilities).not.toHaveBeenCalled()
  view.unmount()
  vi.mocked(canDo).mockReturnValue(false)
  open()
  expect(screen.getByText(/permission to upload files/)).toBeVisible()
  expect(screen.queryByRole('button', { name: 'Create slicer key' })).toBeNull()
})

it('keeps the settings on a refused create and shows the server’s reason', async () => {
  vi.mocked(apiTokens.create).mockRejectedValueOnce(new Error('Complete your training before submitting.'))
  open()
  create()
  expect(await screen.findByRole('alert')).toHaveTextContent('Complete your training')
  expect(screen.getByRole('button', { name: 'Create slicer key' })).toBeEnabled()
  expect(screen.queryByText(sampleValue)).toBeNull()
})

it('keeps a newly created key when resizing from desktop to phone and back', async () => {
  const media = Object.assign(new EventTarget(), { matches: false })
  vi.stubGlobal('matchMedia', () => media)
  open()
  create()
  await screen.findByText(sampleValue)
  for (const matches of [true, false]) {
    act(() => { media.matches = matches; media.dispatchEvent(new Event('change')) })
    expect(screen.getByText(sampleValue)).toBeVisible()
  }
  expect(apiTokens.create).toHaveBeenCalledTimes(1)
})

it('creates a key at phone width for the selected slicer', async () => {
  vi.stubGlobal('matchMedia', () => ({ matches: true }))
  open()
  select('Slicer', 'Bambu Studio')
  expect(screen.getByText(/Select a non-Bambu printer profile/)).toBeVisible()
  expect(screen.getByText(/paste the key into the slicer on your computer/i)).toBeVisible()
  create()
  await screen.findByText(sampleValue)
  expect(screen.getByLabelText('Slicer')).toHaveValue('Bambu Studio')
  expect(apiTokens.create).toHaveBeenCalledExactlyOnceWith({ name: 'Bambu Studio', arrival: 'library', scopes: ['submit:slicer'] })
})

it.each(['repeat', 'unbounded'])('stops %s cost-center pages and explains the failure', async mode => {
  let calls = 0
  vi.mocked(education.listCenters).mockImplementation(async () => {
    calls++
    if (calls > 51) throw new Error('Unbounded pagination')
    return { items: [], next_cursor: mode === 'repeat' ? 'next' : String(calls) }
  })
  open()
  await screen.findByRole('option', { name: 'Send to teacher for review' })
  select('When a file arrives', 'education')
  expect(await screen.findByRole('alert')).toHaveTextContent('Couldn’t load your cost centers')
  expect(calls).toBe(mode === 'repeat' ? 2 : 50)
  expect(screen.getByRole('button', { name: 'Create slicer key' })).toBeDisabled()
})

it('resolves destination names on a fresh Account visit and handles removed destinations', async () => {
  rows = [
    { id: 1, arrival: 'queue', printer_id: 7 },
    { id: 2, arrival: 'queue', printer_id: 8 },
    { id: 3, arrival: 'education', cost_center_id: 3 },
    { id: 4, arrival: 'education', cost_center_id: 88 },
  ] as ApiToken[]
  vi.mocked(printers.get).mockImplementation(async id => {
    if (id === 7) return { name: 'Workshop' } as any
    throw Object.assign(new Error('Removed'), { status: 404 })
  })
  open('/account')
  expect(await screen.findByText('Print queue · Workshop')).toBeVisible()
  expect(await screen.findByText('Print queue · a printer that was removed')).toBeVisible()
  expect(await screen.findByText('Teacher review · Robotics')).toBeVisible()
  expect(await screen.findByText('Teacher review · Cost center unavailable')).toBeVisible()
  expect(screen.queryByText(/#\d+/)).toBeNull()
})

it.each([false, true])('shows generic token destinations without an account identity (cache populated = %s)', async cached => {
  rows = [{ id: 1, arrival: 'queue', printer_id: 7 }, { id: 2, arrival: 'education', cost_center_id: 3 }] as ApiToken[]
  const client = new QueryClient()
  if (cached) {
    const previousAudience = [undefined, undefined, undefined]
    client.setQueryData(['slicer-printer', 7, ...previousAudience], { name: 'Previous printer' })
    client.setQueryData(['slicer-centers', ...previousAudience], [{ id: 3, name: 'Previous center' }])
  }
  render(<QueryClientProvider client={client}><APITokenManager /></QueryClientProvider>)
  await screen.findByText('API Tokens')
  expect(screen.queryAllByText(/Previous printer|Previous center/)).toHaveLength(0)
  expect(screen.getByText('Print queue · a printer')).toBeVisible()
  expect(screen.getByText('Teacher review')).toBeVisible()
  expect(printers.get).not.toHaveBeenCalled()
  expect(education.listCenters).not.toHaveBeenCalled()
})

it.each(['PrusaSlicer', 'SuperSlicer', 'OrcaSlicer', 'Bambu Studio'] as const)('%s connection file', slicer => {
  expect(connectionFile(slicer, 'https://example.test/odin/slicer', 'example', 'My "0.4"; profile', 9)).toMatchSnapshot()
})

it('names the Print buttons for both OrcaSlicer profile types', () => {
  const lastStep = setupSteps('OrcaSlicer')[2]
  expect(lastStep).toContain('Print for a non-Bambu profile')
  expect(lastStep).toContain('Print plate for a Bambu profile')
})
