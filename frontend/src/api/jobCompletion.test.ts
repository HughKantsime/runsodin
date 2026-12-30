import {afterEach,expect,it,vi} from 'vitest'
import {jobCompletion} from './jobCompletion'
import fixture from '../test-fixtures/job-completion-wire.json'
vi.mock('./client',()=>({fetchAPI:vi.fn()}))
import {fetchAPI} from './client'
afterEach(()=>vi.clearAllMocks())
it('uses the server-owned suggestion contract and start-next request fields',async()=>{
 vi.mocked(fetchAPI).mockResolvedValue(fixture.suggestion)
 expect(await jobCompletion.suggestion(201)).toEqual(fixture.suggestion)
 expect(fetchAPI).toHaveBeenCalledWith('/printers/201/next-suggestion')
 await jobCompletion.start(201,{...fixture.request,bed_clear_confirmed:true,attestation:'owner_in_app'})
 expect(fetchAPI).toHaveBeenLastCalledWith('/printers/201/start-next',{method:'POST',body:JSON.stringify(fixture.request)})
 await jobCompletion.timeline(202)
 expect(fetchAPI).toHaveBeenLastCalledWith('/jobs/202/timeline')
})

it('returns the wake refusal so Start next can use a fresh request when the printer is online', async () => {
  const message = 'The plug was switched on and the printer is starting up; no print command was sent'
  vi.mocked(fetchAPI).mockResolvedValueOnce({accepted:true, state:'preparing', job_id:3, attempt_id:'b'.repeat(32)})
    .mockResolvedValueOnce({job_id:3, phase:'refused', message, retry_blocked:true, observation:null})
  const result = await jobCompletion.start(201,{...fixture.request,bed_clear_confirmed:true,attestation:'owner_in_app'})
  expect(result).toMatchObject({success:false, state:'refused', message})
  expect(fetchAPI).toHaveBeenCalledTimes(2)
})

it('polls a staged bed-clear start without repeating its POST', async () => {
  vi.useFakeTimers()
  const attempt = 'b'.repeat(32)
  const color_warnings = [{ filament: 1, position: 9, file_color: '#FF6A13', loaded_color: '#FFFFFF', message: 'New tray colour.' }]
  vi.mocked(fetchAPI).mockResolvedValueOnce({success:false,accepted:true,state:'preparing',job_id:3,attempt_id:attempt})
    .mockResolvedValueOnce({job_id:3,phase:'uploading',retry_blocked:true,observation:null})
    .mockResolvedValueOnce({job_id:3,phase:'start_accepted',color_warnings,retry_blocked:true,observation:null})
  try {
    const pending = jobCompletion.start(201, {...fixture.request, bed_clear_confirmed:true, attestation:'owner_in_app'})
    await vi.runAllTimersAsync()
    expect(await pending).toMatchObject({success:true,state:'dispatched',color_warnings})
    expect(vi.mocked(fetchAPI).mock.calls.filter(call => call[1]?.method === 'POST')).toHaveLength(1)
    expect(fetchAPI).toHaveBeenLastCalledWith(`/jobs/3/dispatch-status?attempt_id=${attempt}`)
  } finally { vi.useRealTimers() }
})
