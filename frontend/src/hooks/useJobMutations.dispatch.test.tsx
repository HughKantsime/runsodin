import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, renderHook, act, waitFor, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { plainRefusal, useJobMutations } from './useJobMutations'
import { dispatchFailure } from '../api/jobDispatch'
import { loadLocale, translator } from '../i18n/translate'
import { jobs } from '../api'
import toast from 'react-hot-toast'
import JobRow from '../components/jobs/JobRow'
vi.mock('../api', () => ({jobs:{dispatch:vi.fn()},approveJob:vi.fn(),rejectJob:vi.fn(),resubmitJob:vi.fn(),bulkOps:{}}))
vi.mock('../permissions', () => ({canDo:()=>true,getCurrentUser:()=>({role:'admin'})}))
vi.mock('react-hot-toast', () => ({default:Object.assign(vi.fn(),{success:vi.fn(),error:vi.fn()})}))
afterEach(() => {cleanup();vi.clearAllMocks()})
it.each(['de', 'es', 'it', 'ja'] as const)('localizes ACE slot refusals for job dispatch and Start next in %s', async locale => {
  await loadLocale(locale)
  const t = translator(locale)
  for (const [status, detail] of Object.entries({
    runout: 'Slot 2 has run out. Load filament, then try again.', empty: 'Slot 2 is empty.',
    moving: 'Slot 2 is moving. Wait until it is ready.', unreported: 'Slot 2 is not reported by the filament hub.',
    no_type: 'Slot 2 reports no filament type.',
  })) {
    const message = 's1_slot_unusable: ' + detail
    const translated = t('jobAction.slot_' + status, { number: 2 })
    expect(plainRefusal(message, undefined, t)).toBe(translated)
    expect(dispatchFailure(message, t)).toBe(translated)
    expect(translated).toContain('2')
    expect(translated).not.toEqual(detail)
  }
})
it.each(['en', 'de', 'es', 'it', 'ja'] as const)('translates every slot in one refusal without losing warnings in %s', async locale => {
  await loadLocale(locale)
  const t = translator(locale)
  const detail = 'Slot 2 has run out. Load filament, then try again. Slot 1 is empty. Slot 3 reports no filament type.'
  const message = 's1_slot_unusable: ' + detail
  const translated = [t('jobAction.slot_runout', { number: 2 }), t('jobAction.slot_empty', { number: 1 }),
    t('jobAction.slot_no_type', { number: 3 })].join(' ')
  expect(plainRefusal(message, undefined, t)).toBe(translated)
  expect(dispatchFailure(message, t)).toBe(translated)
  if (locale === 'en') expect(translated).toBe(detail)
  const warning = ' Additional checks required.'
  expect(plainRefusal(message + warning, undefined, t)).toBe(detail + warning)
  expect(dispatchFailure(message + warning, t)).toBe(message + warning)
})
it.each(['de', 'es', 'it', 'ja'] as const)('translates split print failures in %s and preserves warnings', async locale => {
  await loadLocale(locale)
  const t = translator(locale)
  const upload = 'The file upload was not confirmed. No print command was sent.'
  const saved = 'The file was uploaded, but ODIN cannot identify the saved file and will not start the print.'
  expect(plainRefusal(saved, undefined, t)).toBe(t('jobAction.upload_unidentified'))
  const start = 'The printer refused to start the print. Check the printer.'
  expect(plainRefusal(upload, undefined, t)).toBe(t('jobAction.upload_unconfirmed'))
  expect(plainRefusal(start, undefined, t)).toBe(t('jobAction.start_refused'))
  const warning = start + ' Additional checks required.'
  expect(plainRefusal(warning, undefined, t)).toBe(warning)
})

it('allows a fresh send only after a confirmed wake refusal and never retries automatically', async () => {
  const message = 'The plug was switched on and the printer is starting up; no print command was sent'
  vi.mocked(jobs.dispatch).mockResolvedValue({confirmation: 'unconfirmed',
    status: {job_id: 53, phase: 'refused', message, retry_blocked: true, observation: null}})
  const client = new QueryClient()
  const wrapper = ({children}:any) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
  const {result} = renderHook(() => useJobMutations(), {wrapper})
  act(() => result.current.dispatchJob.mutate(53))
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(translator('en')('dispatch.printer_waking'), expect.anything()))
  expect(result.current.dispatchFencedIds.has(53)).toBe(false)
  expect(jobs.dispatch).toHaveBeenCalledTimes(1)
  client.clear()
})

it('keeps an unconfirmed job fenced and shows uncertainty without success', async () => {
  vi.mocked(jobs.dispatch).mockResolvedValue({confirmation:'unconfirmed'})
  const client = new QueryClient({defaultOptions:{mutations:{retry:3}}})
  const wrapper = ({children}:any) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
  const {result} = renderHook(()=>useJobMutations(),{wrapper})
  act(()=>result.current.dispatchJob.mutate(53))
  await waitFor(()=>expect(result.current.dispatchFencedIds.has(53)).toBe(true))
  expect(toast.success).not.toHaveBeenCalled()
  expect(toast).toHaveBeenCalledWith(expect.stringContaining('unconfirmed'),expect.anything())
  render(<table><tbody><JobRow job={{id:53,item_name:'Test',status:'scheduled',printer_id:59,priority:3,quantity:1}} onAction={vi.fn()} isSelected={false} onToggleSelect={vi.fn()} dispatchFenced /></tbody></table>)
  expect(screen.getByRole('button',{name:'Dispatch requires verification'})).toBeDisabled()
  expect(jobs.dispatch).toHaveBeenCalledTimes(1)
  client.clear()
})
it('does not retry a rejected hardware POST even with global retries enabled', async () => {
  vi.mocked(jobs.dispatch).mockRejectedValue(new Error('Unavailable tray'))
  const client = new QueryClient({defaultOptions:{mutations:{retry:3,retryDelay:0}}})
  const wrapper = ({children}:any) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
  const {result} = renderHook(()=>useJobMutations(),{wrapper})
  act(()=>result.current.dispatchJob.mutate(53))
  await waitFor(()=>expect(result.current.dispatchJob.isError).toBe(true))
  expect(jobs.dispatch).toHaveBeenCalledTimes(1)
  client.clear()
})
it.each(['refused', 'needs_reconciliation'] as const)('shows the server nozzle mismatch for %s', async phase => {
  const message = 'nozzle_mismatch: left nozzle requires Standard; installed High Flow'
  vi.mocked(jobs.dispatch).mockResolvedValue({confirmation: 'unconfirmed', status: {job_id: 53, phase, message, retry_blocked: true, observation: null}})
  const client = new QueryClient()
  const wrapper = ({children}:any) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
  const {result} = renderHook(() => useJobMutations(), {wrapper})
  act(() => result.current.dispatchJob.mutate(53))
  // The server's reason is shown as a sentence (its code prefix dropped) and stays up long enough to read.
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith('left nozzle requires Standard; installed High Flow', { duration: 15000 }))
  expect(toast.success).not.toHaveBeenCalled()
  client.clear()
})

it('shows the accepted dispatch colour warning', async () => {
  const warning = { filament: 1, position: 9, file_color: '#FF6A13', loaded_color: '#FFFFFF', message: 'Position 9 now holds white.' }
  vi.mocked(jobs.dispatch).mockResolvedValue({confirmation: 'accepted', status: {job_id: 53, phase: 'start_accepted', message: 'Started', color_warnings: [warning], retry_blocked: true, observation: null}})
  const client = new QueryClient()
  const wrapper = ({children}:any) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
  const {result} = renderHook(() => useJobMutations(), {wrapper})
  act(() => result.current.dispatchJob.mutate(53))
  await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Start accepted. Waiting for printer progress. ' + warning.message))
  client.clear()
})

it('uses position in the ams_mapping_required hint for an H3C rack printer and slot elsewhere', async () => {
  const message = 'ams_mapping_required: Choose a position for each H3C filament.'
  vi.mocked(jobs.dispatch).mockResolvedValue({confirmation: 'unconfirmed', status: {job_id: 53, phase: 'refused', message, retry_blocked: true, observation: null}})

  const rackClient = new QueryClient()
  rackClient.setQueryData(['job', 53], { id: 53, printer_id: 9, ams_preview: { rack_mapping: [] } })
  const rackWrapper = ({children}:any) => <QueryClientProvider client={rackClient}>{children}</QueryClientProvider>
  const rackHook = renderHook(() => useJobMutations(), {wrapper: rackWrapper})
  act(() => rackHook.result.current.dispatchJob.mutate(53))
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(
    'Choose a position for each H3C filament. To fix it: open the job with the pencil button and choose a filament position for each colour.',
    { duration: 15000 }
  ))
  rackClient.clear()

  vi.clearAllMocks()
  const nonRackClient = new QueryClient()
  nonRackClient.setQueryData(['jobs', 'list'], { pages: [{ items: [{ id: 54, printer_id: 10 }] }] })
  nonRackClient.setQueryData(['printers'], [{ id: 10, api_type: 'bambu', model: 'X1C' }])
  vi.mocked(jobs.dispatch).mockResolvedValue({confirmation: 'unconfirmed', status: {job_id: 54, phase: 'refused', message: 'ams_mapping_required: Choose a tray for each filament.', retry_blocked: true, observation: null}})
  const nonRackWrapper = ({children}:any) => <QueryClientProvider client={nonRackClient}>{children}</QueryClientProvider>
  const nonRackHook = renderHook(() => useJobMutations(), {wrapper: nonRackWrapper})
  act(() => nonRackHook.result.current.dispatchJob.mutate(54))
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(
    'Choose a tray for each filament. To fix it: open the job with the pencil button and choose a filament slot for each colour.',
    { duration: 15000 }
  ))
  nonRackClient.clear()
})

it('uses the reassigned printer for a refusal when an older query still has the rack mapping', async () => {
  const client = new QueryClient()
  client.setQueryData(['jobs', 'detail', 53], { id: 53, printer_id: 10 }, { updatedAt: 200 })
  client.setQueryData(['jobs', 'list', 'scheduled'], {
    pages: [{ items: [{ id: 53, printer_id: 9, ams_preview: { rack_mapping: [] } }] }],
  }, { updatedAt: 100 })
  client.setQueryData(['printers'], [{ id: 9, model: 'H3C', api_type: 'bambu' }, { id: 10, model: 'X1C', api_type: 'bambu' }])
  vi.mocked(jobs.dispatch).mockRejectedValue(new Error('ams_mapping_required: Choose filament.'))
  const wrapper = ({children}:any) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
  const { result } = renderHook(() => useJobMutations(), { wrapper })
  act(() => result.current.dispatchJob.mutate(53))
  await waitFor(() => expect(result.current.dispatchJob.isError).toBe(true))
  expect(toast.error).toHaveBeenCalledWith(expect.stringContaining('choose a filament slot'), { duration: 15000 })
  client.clear()
})

it('finds a rack printer in the full list when the active list omits it', async () => {
  const client = new QueryClient()
  const active = { id: 10, model: 'X1C' }
  client.setQueryData(['printers', 'active'], [active])
  client.setQueryData(['printers'], [active, { id: 9, model: 'H3C' }])
  vi.mocked(jobs.dispatch).mockRejectedValue(new Error('ams_mapping_required: Choose filament.'))
  const wrapper = ({children}: any) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
  const { result } = renderHook(() => useJobMutations(), { wrapper })
  act(() => result.current.dispatchJob.mutate({ id: 53, printer_id: 9 }))
  await waitFor(() => expect(result.current.dispatchJob.isError).toBe(true))
  expect(toast.error).toHaveBeenCalledWith(expect.stringContaining('choose a filament position'), { duration: 15000 })
  client.clear()
})

const rackJob = { id: 53, printer_id: 9, ams_preview: { rack_mapping: [] } }
const regularJob = { id: 53, printer_id: 10, printer: { model: 'X1C' } }
it.each([
  { reason: 'Choose a position for each H3C filament.', target: regularJob, cached: regularJob, hint: 'position' },
  { reason: 'Choose an ACE slot for every file filament', target: rackJob, cached: rackJob, hint: 'slot' },
  { reason: 'Choose filament.', target: rackJob, cached: regularJob, hint: 'position' },
  { reason: 'Choose filament.', target: regularJob, cached: rackJob, hint: 'slot' },
  { reason: 'Choose filament.', target: 53, cached: rackJob, hint: 'slot' },
])('uses the dispatch evidence for $reason (target $target, hint $hint)', async ({ reason, target, cached, hint }) => {
  const client = new QueryClient()
  client.setQueryData(['job', 53], regularJob, { updatedAt: 100 })
  client.setQueryData(['jobs', 'list'], { pages: [{ items: [cached] }, { items: [] }] }, { updatedAt: 200 })
  vi.mocked(jobs.dispatch).mockRejectedValue(new Error('ams_mapping_required: ' + reason))
  const wrapper = ({ children }: any) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
  const { result } = renderHook(() => useJobMutations(), { wrapper })
  act(() => result.current.dispatchJob.mutate(target))
  await waitFor(() => expect(result.current.dispatchJob.isError).toBe(true))
  expect(toast.error).toHaveBeenCalledWith(expect.stringContaining('choose a filament ' + hint), { duration: 15000 })
  expect(vi.mocked(jobs.dispatch).mock.calls[0][0]).toBe(53)
  client.clear()
})

it('uses a rack row even if an empty job detail has a later cache timestamp', async () => {
  const client = new QueryClient()
  const detail = client.getQueryCache().build(client, { queryKey: ['job', 53] })
  detail.setState({ dataUpdatedAt: 200 })
  client.setQueryData(['jobs', 'list'], { pages: [{ items: [rackJob] }] }, { updatedAt: 100 })
  vi.mocked(jobs.dispatch).mockResolvedValue({ confirmation: 'unconfirmed', status: {
    job_id: 53, phase: 'refused', message: 'ams_mapping_required: Choose filament.',
    retry_blocked: true, observation: null,
  } })
  const wrapper = ({ children }: any) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
  const { result } = renderHook(() => useJobMutations(), { wrapper })
  act(() => result.current.dispatchJob.mutate(53))
  await waitFor(() => expect(toast.error).toHaveBeenCalledWith(
    expect.stringContaining('choose a filament position'), { duration: 15000 }))
  client.clear()
})
