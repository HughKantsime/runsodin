import { screen, cleanup, fireEvent, within } from '@testing-library/react'
import { renderWithCurrency as render } from '../../test/renderWithCurrency'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import ArchivesPage from './Archives'
import { I18nProvider } from '../../contexts/I18nContext'
import { loadLocale } from '../../i18n/translate'
import { fetchAPI } from '../../api/client'
vi.mock('../../api/client', () => ({ fetchAPI: vi.fn() }))
vi.mock('../../permissions', () => ({ canDo: () => true, getCurrentUser: () => ({ role: 'admin', group_id: 1 }) }))
const state=vi.hoisted(()=>({data:undefined as any,loading:false,error:false,compare:undefined as any,refetch:vi.fn()}))
vi.mock('@tanstack/react-query',()=>({
 useQuery:({queryKey}:any)=>queryKey[0]==='archives'?{data:state.data,isLoading:state.loading,isError:state.error,refetch:state.refetch}:queryKey[0]==='archive-compare'?{data:state.compare,isLoading:false}:queryKey[0]==='archive-ams-preview'?{data:undefined,isLoading:false}:{data:[]},
 useMutation:()=>({mutate:vi.fn(),isPending:false}),useQueryClient:()=>({invalidateQueries:vi.fn()})
}))
function mount(){return render(<MemoryRouter><ArchivesPage/></MemoryRouter>)}
beforeEach(()=>{state.data=undefined;state.loading=false;state.error=false;state.compare=undefined;state.refetch.mockReset()})
afterEach(() => { cleanup(); localStorage.removeItem('odin-locale') })
test('successful empty archive result displays honest empty state',()=>{
 state.data={items:[],total:0};mount();expect(screen.getByText('No archived prints yet')).toBeInTheDocument()
})
test('pending archive request does not claim empty history',()=>{
 state.loading=true;mount();expect(screen.getByText('Loading...')).toBeInTheDocument();expect(screen.queryByText('No archived prints yet')).not.toBeInTheDocument()
})
test('failed archive request reports unavailable history and offers real retry',()=>{
 state.error=true;mount();expect(screen.getByRole('alert')).toHaveTextContent('Archive history unavailable');expect(screen.queryByText('No archived prints yet')).not.toBeInTheDocument();fireEvent.click(screen.getByRole('button',{name:'Retry'}));expect(state.refetch).toHaveBeenCalledOnce()
})
test('failed refresh with cached empty result does not assert no archived prints',()=>{
 state.error=true;state.data={items:[],total:0};mount();expect(screen.getByRole('alert')).toHaveTextContent('Archive history unavailable');expect(screen.queryByText('No archived prints yet')).not.toBeInTheDocument()
})

function archivedPrint(grams:number|null){return {id:9,print_name:'Synthetic measurement',printer_display:'Synthetic printer',status:'completed',actual_duration_seconds:60,filament_used_grams:grams,tags:[],started_at:null,completed_at:null}}
test('recorded zero filament stays distinct from unknown in table',()=>{
 state.data={items:[archivedPrint(0)],total:1};mount();const row=screen.getByText('Synthetic measurement').closest('tr')!;expect(within(row).getByText('0.0g')).toBeInTheDocument()
})
test('unknown filament remains unspecified rather than invented zero',()=>{
 state.data={items:[archivedPrint(null)],total:1};mount();expect(screen.queryByText('0.0g')).not.toBeInTheDocument();fireEvent.click(screen.getByText('Synthetic measurement'));expect(within(screen.getByRole('dialog')).queryByText('0.0g')).not.toBeInTheDocument()
})

test('recorded zero filament stays visible in archive detail',()=>{
 state.data={items:[archivedPrint(0)],total:1};mount();fireEvent.click(screen.getByText('Synthetic measurement'));expect(within(screen.getByRole('dialog')).getByText('0.0g')).toBeInTheDocument()
})
test('comparison distinguishes recorded zero filament and cost from unknown',()=>{
 const a={...archivedPrint(0),cost_estimate:0};const b={...archivedPrint(null),id:10,print_name:'Synthetic unknown',cost_estimate:null};state.data={items:[a,b],total:2};state.compare={a,b,diff:{filament_used_grams:true,cost_estimate:true}};mount();screen.getAllByRole('checkbox').forEach(box=>fireEvent.click(box));fireEvent.click(screen.getByRole('button',{name:'Compare'}));const dialog=within(screen.getByRole('dialog'));expect(dialog.getByText('0.0g')).toBeInTheDocument();expect(dialog.getByText('EUR 0.00')).toBeInTheDocument()
})

test('archive detail corrects the exact linked print outcome',async()=>{
 vi.mocked(fetchAPI).mockResolvedValue({status:'cancelled'})
 state.data={items:[{...archivedPrint(50),status:'failed',job_id:901,print_job_id:902,failure_correction_allowed:true,failure_correction:{by:'Operator',at:'2026-11-14T12:00:00Z',reason_label:'Other',note:''}}],total:1}
 mount();fireEvent.click(screen.getByText('Synthetic measurement'))
 fireEvent.click(within(screen.getByRole('dialog')).getByRole('button',{name:'Back to cancelled'}))
 fireEvent.click(screen.getByRole('button',{name:'Confirm back to cancelled'}))
 expect(fetchAPI).toHaveBeenCalledWith('/print-jobs/902/undo-failure',{method:'POST'})
})

test.each(['classic', 'foundry'])('%s retains printer-recorded failed to cancelled action', family => {
 document.documentElement.dataset.themeFamily=family
 vi.mocked(fetchAPI).mockReset().mockResolvedValue({status:'cancelled'})
 state.data={items:[{...archivedPrint(50),status:'failed',job_id:901,print_job_id:902}],total:1}
 mount();fireEvent.click(screen.getByText('Synthetic measurement'))
 fireEvent.click(screen.getByRole('button',{name:'Correct outcome to cancelled'}))
 expect(fetchAPI).toHaveBeenCalledWith('/jobs/901/outcome',{method:'POST',body:JSON.stringify({status:'cancelled',from_status:'failed',print_id:902})})
 document.documentElement.removeAttribute('data-theme-family')
})

test('unresolved rows show a settlement badge and a filament filter', () => {
 state.data={items:[{...archivedPrint(40),accounting_state:'unresolved',settleable:true,accounting_badge:'Needs its filament settled'}],total:1};mount()
 expect(screen.getByText('Needs its filament settled')).toBeInTheDocument()
 fireEvent.change(screen.getByLabelText('Filter by filament accounting'),{target:{value:'unresolved'}})
 expect(screen.getByLabelText('Filter by filament accounting')).toHaveValue('unresolved')
})

test.each([
  ['needs_settling', 'Needs its filament settled', 'Filament muss noch abgerechnet werden'],
  ['records_disagree', 'Records disagree', 'Angaben stimmen nicht überein'],
  ['future_badge', 'Check the spool', 'Check the spool'],
  [undefined, 'Records disagree', 'Records disagree'],
])('German archive list shows the badge for %s', async (text, label, expected) => {
  await loadLocale('de')
  localStorage.setItem('odin-locale', 'de')
  state.data = { items: [{ ...archivedPrint(40), accounting_badge: label, accounting_badge_text: text }], total: 1 }
  render(<I18nProvider localOnly><MemoryRouter><ArchivesPage /></MemoryRouter></I18nProvider>)
  expect(screen.getByText(expected)).toBeVisible()
})

test('an archive without a badge hides even a known badge identifier', () => {
  state.data = { items: [{ ...archivedPrint(40), accounting_badge: null, accounting_badge_text: 'needs_settling' }], total: 1 }
  mount()
  expect(screen.getByText('Synthetic measurement')).toBeVisible()
  expect(screen.queryByText('Needs its filament settled')).not.toBeInTheDocument()
})

test.each(['import', 'education', 'records', 'reconciliation'])('%s has no actionable filament badge', kind => {
 state.data={items:[{...archivedPrint(40),accounting_state:kind==='reconciliation'?'reconciliation_required':'unresolved',settleable:false,accounting_badge:kind==='records'?'Records disagree':null}],total:1};mount()
 expect(screen.queryByText('Needs its filament settled')).not.toBeInTheDocument()
 if(kind==='records') expect(screen.getByText('Records disagree')).toBeInTheDocument()
})

test.each(['reject', 'good'])('an archived failure with a print answer of %s shows only the print control', answer => {
 const at = '2026-12-03T12:00:00Z'
 state.data = { items: [{ ...archivedPrint(50), status: 'failed', job_id: 901, print_job_id: 902,
   outcome_answer: { answer, by: 'Operator', at }, outcome_answer_allowed: true,
   failure_correction: answer === 'reject' ? { by: 'Operator', at, reason_label: 'Other', note: '' } : null }], total: 1 }
 mount()
 fireEvent.click(screen.getByText('Synthetic measurement'))
 const detail = within(screen.getByRole('dialog'))
 expect(detail.getByRole('button', { name: 'Change' })).toBeVisible()
 expect(detail.queryByRole('button', { name: 'Correct outcome to cancelled' })).toBeNull()
})

test('archive detail keeps a change warning when the refreshed print returns to completed', async () => {
 const warning = 'Archive 904 was added after the correction; it was left unchanged.'
 const good = { answer: 'good', by: 'Operator', at: '2026-12-03T12:00:00Z' }
 const archive = { ...archivedPrint(50), id: 903, status: 'failed', job_id: 901, print_job_id: 902,
   outcome_answer: { ...good, answer: 'reject', at: '2026-12-02T12:00:00Z' }, outcome_answer_allowed: true,
   completed_at: good.at, failure_correction: { by: 'Operator', at: good.at, reason_label: 'Other', note: '' } }
 state.data = { items: [archive], total: 1 }
 vi.mocked(fetchAPI).mockResolvedValue({ outcome_answer: good, warnings: [warning] })
 const view = mount()
 fireEvent.click(screen.getByText('Synthetic measurement'))
 fireEvent.click(screen.getByRole('button', { name: 'Change' }))
 fireEvent.click(screen.getByRole('button', { name: 'Good' }))
 expect(await screen.findByText(warning)).toBeVisible()
 state.data = { items: [{ ...archive, status: 'completed', outcome_answer: good, failure_correction: null }], total: 1 }
 view.rerender(<MemoryRouter><ArchivesPage /></MemoryRouter>)
 expect(within(screen.getByRole('dialog')).getByText(warning)).toBeVisible()
})

test.each([10, 20])('a confirmed single material shows the sliced weight beside the %i g AMS reading', reading => {
  const print = { ...archivedPrint(3), ams_grams: reading, accounting_state: 'accounted',
    consumption: [{ spool_id: 16, grams_used: 3, measured_grams: reading, quantity_provenance: 'sliced_confirmed' }] }
  state.data = { items: [print], total: 1 }
  mount()
  const row = screen.getByText(print.print_name).closest('tr')!
  fireEvent.click(screen.getByText(print.print_name))
  for (const view of [row, screen.getByRole('dialog')]) {
    expect(view).toHaveTextContent('3.0g From the sliced file')
    expect(view).toHaveTextContent(`AMS reading ${reading}.0g`)
  }
})

test('list, detail and comparison show the sliced total and identify the AMS reading', () => {
  const a = { ...archivedPrint(405.2), ams_grams: 10, accounting_state: 'unresolved',
    consumption: [{ slot_number: 6, grams_used: 9.97, measured_grams: 10 }, { slot_number: 1, grams_used: 395.23 }] }
  const b = { ...archivedPrint(20), id: 10, print_name: 'Other' }
  state.data = { items: [a, b], total: 2 }
  state.compare = { a, b, diff: { filament_used_grams: { a: 405.2, b: 20 } } }
  mount()
  const check = (element: HTMLElement) => {
    expect(element).toHaveTextContent('405.2g From the sliced file')
    expect(element).toHaveTextContent('AMS reading 10.0g')
  }
  expect(screen.getByText('Other').closest('tr')).toHaveTextContent('20.0g')
  check(screen.getByText(a.print_name).closest('tr')!)
  fireEvent.click(screen.getByText(a.print_name))
  const detail = screen.getByRole('dialog')
  check(detail)
  expect(detail).toHaveTextContent('Slot 6: 10.0 g from the sliced file · AMS reading 10.0 g')
  fireEvent.keyDown(detail, { key: 'Escape' })
  screen.getAllByRole('checkbox').forEach(box => fireEvent.click(box))
  fireEvent.click(screen.getByRole('button', { name: 'Compare' }))
  check(screen.getByRole('dialog'))
})


test.each([true, false])('slot comparison labels only a proven gap as incomplete (%s)', incomplete => {
  const print = { ...archivedPrint(100), accounting_state: 'unresolved', ams_incomplete: incomplete,
    consumption: [{ slot_number: 6, grams_used: 40, measured_grams: 80 },
      { slot_number: 1, grams_used: 60, measured_grams: incomplete ? null : 20 }] }
  state.data = { items: [print], total: 1 }
  mount()
  fireEvent.click(screen.getByText(print.print_name))
  const detail = screen.getByRole('dialog')
  expect(detail).toHaveTextContent('Slot 6: 40.0 g from the sliced file · AMS reading 80.0 g')
  if (incomplete) {
    expect(detail).toHaveTextContent('AMS reading (incomplete)')
    expect(detail).toHaveTextContent('Slot 1: 60.0 g from the sliced file · No AMS reading')
  } else {
    expect(detail).not.toHaveTextContent('incomplete')
    expect(detail).toHaveTextContent('Slot 1: 60.0 g from the sliced file · AMS reading 20.0 g')
  }
})
