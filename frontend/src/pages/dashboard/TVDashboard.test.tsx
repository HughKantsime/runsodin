import { act, render, screen, fireEvent, cleanup } from '@testing-library/react'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import TVDashboard from './TVDashboard'
const state=vi.hoisted(()=>({printers:[] as any[],alerts:{print_failed:0,spool_low:0,maintenance_overdue:0,total:0},navigate:vi.fn(),printerError:false,alertError:false,loading:false,alertLoading:false,retry:vi.fn()}))
vi.mock('react-router-dom',()=>({useNavigate:()=>state.navigate}))
vi.mock('@tanstack/react-query',()=>({useQuery:({queryKey}:any)=>({data:queryKey[0]==='printers'?state.printers:state.alerts,isLoading:queryKey[0]==='printers'?state.loading:state.alertLoading,isError:queryKey[0]==='printers'?state.printerError:state.alertError,refetch:state.retry})}))
vi.mock('../../BrandingContext',()=>({useBranding:()=>({app_name:'Test farm'})}))
vi.mock('../../hooks/useWebRTC',()=>({default:()=>({videoRef:{current:null},status:'connecting'})}))
const printer=(id:number,extra={})=>({id,name:`Printer ${id}`,online:true,gcode_state:'IDLE',...extra})
beforeEach(()=>{vi.useFakeTimers();vi.setSystemTime(new Date('2026-10-11T12:00:00Z'));state.printers=[];state.alerts={print_failed:0,spool_low:0,maintenance_overdue:0,total:0};state.navigate.mockReset();state.retry.mockReset();state.printerError=false;state.alertError=false;state.loading=false;state.alertLoading=false})
afterEach(()=>{cleanup();vi.useRealTimers()})
test('Classic fleet totals include paused jobs outside the visible page', () => {
  const last_seen = new Date().toISOString()
  state.printers = Array.from({ length: 13 }, (_, i) => printer(i + 1, { last_seen }))
  state.printers[0].gcode_state = 'RUNNING'
  state.printers[12] = printer(13, { last_seen, gcode_state: 'PAUSE', hms_errors: [{ code: 'Synthetic HMS' }] })
  state.alerts = { print_failed: 1, spool_low: 1, maintenance_overdue: 0, total: 2 }
  render(<TVDashboard />)
  expect(screen.getByText('1/13 Printing')).toBeInTheDocument()
  expect(screen.getByText('1 Paused')).toBeInTheDocument()
  expect(screen.queryByText('1 Error')).toBeNull()
  expect(screen.getByText('2 Active Alerts')).toBeInTheDocument()
  expect(screen.getAllByTestId('tv-printer-card')).toHaveLength(12)
})

test.each(['classic', 'foundry'])('%s TV counts a paused printer with a fault in the fleet header', family => {
  document.documentElement.dataset.themeFamily = family
  try {
    const last_seen = new Date().toISOString()
    state.printers = [
      ...[1, 2, 3].map(id => printer(id, { last_seen, gcode_state: 'RUNNING' })),
      printer(4, { last_seen, gcode_state: 'PAUSE', hms_errors: [{ code: 'HMS-1' }] }),
      printer(5, { last_seen }),
    ]
    render(<TVDashboard />)
    if (family === 'foundry') {
      expect(screen.getByText('4/5 Printing')).toBeVisible()
      expect(screen.getByText('1 Error')).toBeVisible()
      expect(screen.queryByText('1 Paused')).toBeNull()
    } else {
      expect(screen.getByText('3/5 Printing')).toBeVisible()
      expect(screen.getByText('1 Paused')).toHaveClass('text-[var(--status-warning)]')
      expect(screen.queryByText('1 Error')).toBeNull()
    }
  } finally { cleanup(); delete document.documentElement.dataset.themeFamily }
})

test('Classic TV ignores an offline fault and counts a printer needing attention without a fault', () => {
  state.printers = [printer(1, { last_seen: null, gcode_state: 'RUNNING', hms_errors: [{ code: 'Old fault' }] })]
  const view = render(<TVDashboard />)
  expect(screen.getByTestId('tv-printer-status')).toHaveTextContent('Offline')
  expect(screen.queryByText('1 Error')).toBeNull()
  expect(screen.getByText('0/1 Printing')).toBeVisible()
  expect(screen.queryByText('0 Paused')).toBeNull()
  state.printers = [printer(2, { last_seen: new Date().toISOString(), display_state: 'needs_attention' })]
  view.rerender(<TVDashboard />)
  expect(screen.getByText('1 Error')).toBeVisible()
})

test('rotates twelve-card pages every thirty seconds, wraps and clears timers on exit',()=>{
 state.printers=Array.from({length:13},(_,i)=>printer(i+1));const view=render(<TVDashboard/>);
 act(()=>vi.advanceTimersByTime(29999));expect(screen.getAllByTestId('tv-printer-card')).toHaveLength(12);
 act(()=>vi.advanceTimersByTime(1));expect(screen.getAllByTestId('tv-printer-card')).toHaveLength(1);expect(screen.getByText('Printer 13')).toBeInTheDocument();
 act(()=>vi.advanceTimersByTime(30000));expect(screen.getAllByTestId('tv-printer-card')).toHaveLength(12);
 view.unmount();expect(vi.getTimerCount()).toBe(0);fireEvent.keyDown(window,{key:'Escape'});expect(state.navigate).not.toHaveBeenCalled()
})
test('shrinking a fleet resets an out-of-range page',()=>{
 state.printers=Array.from({length:13},(_,i)=>printer(i+1));const view=render(<TVDashboard/>);act(()=>vi.advanceTimersByTime(30000));state.printers=[printer(1)];view.rerender(<TVDashboard/>);expect(screen.getByText('Printer 1')).toBeInTheDocument();expect(screen.getAllByTestId('tv-printer-card')).toHaveLength(1)
})
test('renders printing progress, job and ETA while disabled cameras have no video',()=>{
 state.printers=[printer(1,{gcode_state:'RUNNING',last_seen:new Date().toISOString(),mc_percent:45,mc_remaining_time:75,gcode_file:'Test job',camera_url:'synthetic',camera_enabled:false})];render(<TVDashboard/>);expect(screen.getByTestId('tv-printer-status')).toHaveTextContent('Printing');expect(screen.getByTestId('tv-printer-progress')).toHaveTextContent('45%');expect(screen.getByTestId('tv-printer-job')).toHaveTextContent('Test job');expect(screen.getByText('ETA 1h 15m')).toBeInTheDocument();expect(document.querySelector('video')).toBeNull()
})
test('exit button and Escape navigate back to dashboard',()=>{
 render(<TVDashboard/>);fireEvent.click(screen.getByTitle('Exit TV Mode (Esc)'));fireEvent.keyDown(window,{key:'Escape'});expect(state.navigate.mock.calls).toEqual([['/'],['/']]);expect(screen.getByText('No active alerts')).toBeInTheDocument()
})

test('printer failure is explicit, offers retry and does not invent empty fleet totals',()=>{
 state.printerError=true;render(<TVDashboard/>);expect(screen.getByRole('alert')).toHaveTextContent('Printer data unavailable');expect(screen.queryByText('0/0 Printing')).not.toBeInTheDocument();fireEvent.click(screen.getByRole('button',{name:'Retry printer data'}));expect(state.retry).toHaveBeenCalledOnce()
})
test('alert failure never claims no active alerts',()=>{
 state.alertError=true;render(<TVDashboard/>);expect(screen.getByText('Alert status unavailable')).toBeInTheDocument();expect(screen.queryByText('No active alerts')).not.toBeInTheDocument()
})
test('initial loading exposes status and does not assert a zero fleet',()=>{
 state.loading=true;render(<TVDashboard/>);expect(screen.getByRole('status')).toHaveTextContent('Loading printers');expect(screen.queryByText('0/0 Printing')).not.toBeInTheDocument()
})

test('loading alert state does not assert no active alerts',()=>{
 state.alertLoading=true;render(<TVDashboard/>);expect(screen.getByText('Loading alerts')).toBeInTheDocument();expect(screen.queryByText('No active alerts')).not.toBeInTheDocument()
})
test('failed printer refresh suppresses cached fleet totals and cards',()=>{
 state.printers=[printer(1,{gcode_state:'RUNNING',hms_errors:[{code:'Synthetic HMS'}]})];state.printerError=true;render(<TVDashboard/>);expect(screen.queryByText('1/1 Printing')).not.toBeInTheDocument();expect(screen.queryByText('1 Error')).not.toBeInTheDocument();expect(screen.queryByTestId('tv-printer-card')).not.toBeInTheDocument();expect(screen.getByRole('alert')).toHaveTextContent('Printer data unavailable')
})

test.each([false, true])('TV shows Paused and keeps progress (fault %s)', fault => {
  state.printers = [printer(1, { last_seen: new Date().toISOString(), gcode_state: 'PAUSE', mc_percent: 42,
    hms_errors: fault ? [{ code: 'HMS-1' }] : [] })]
  render(<TVDashboard />)
  const label = screen.getByTestId('tv-printer-status')
  expect(label).toHaveTextContent(/^Paused$/)
  expect(label).toHaveClass('text-[var(--status-warning)]')
  expect(label.previousElementSibling).toHaveClass('bg-[var(--status-warning)]')
  expect(screen.getByTestId('tv-printer-progress')).toHaveTextContent('42%')
  if (fault) expect(screen.getByText('HMS-1')).toBeVisible()
})

test.each([false, true])('Foundry TV keeps its original status and fault visibility (fault %s)', fault => {
  document.documentElement.dataset.themeFamily = 'foundry'
  try {
    state.printers = [printer(1, { last_seen: new Date().toISOString(), gcode_state: 'PAUSE',
      hms_errors: fault ? [{ code: 'HMS-1' }] : [] })]
    render(<TVDashboard />)
    expect(screen.getByTestId('tv-printer-status')).toHaveTextContent(fault ? 'Error' : 'Printing')
    expect(screen.queryByText('HMS-1')).toBeNull()
  } finally { delete document.documentElement.dataset.themeFamily }
})
