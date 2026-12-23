import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { BrowserRouter, MemoryRouter, Routes, Route } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import App from '../App'
import SystemTab from '../components/admin/SystemTab'
import RoleGate from '../components/auth/RoleGate'
import Modal from '../components/ui/Modal'
import ProgressBar from '../components/ui/ProgressBar'
import JobTableHeader from '../components/jobs/JobTableHeader'
const state=vi.hoisted(()=>({access:true,download:vi.fn()}))
vi.mock('../api',()=>({setup:{status:vi.fn().mockResolvedValue({needs_setup:false})},stats:{get:vi.fn().mockResolvedValue({})},printers:{list:vi.fn().mockResolvedValue([])},pricingConfig:{get:vi.fn().mockResolvedValue({ui_mode:'advanced'})},getEducationMode:vi.fn().mockResolvedValue({enabled:false}),fetchAPI:vi.fn().mockResolvedValue({}),config:{getNetwork:vi.fn().mockResolvedValue({})},backups:{list:vi.fn().mockResolvedValue([])},downloadBlob:state.download,adminBundle:{download:state.download}}))
vi.mock('../permissions',()=>({canAccessPage:()=>state.access,clearSensitiveBrowserState:vi.fn()}))
vi.mock('../BrandingContext',()=>({useBranding:()=>({app_name:'Synthetic farm'})}))
vi.mock('../LicenseContext',()=>({useLicense:()=>({tier:'community',isPro:false,hasFeature:()=>false,isProPage:()=>false})}))
vi.mock('../contexts/OrgContext',()=>({useOrg:()=>({orgId:1})}))
vi.mock('../hooks/useWebSocket',()=>({default:()=>null}))
vi.mock('../hooks/useKeyboardShortcuts',()=>({default:()=>({showHelp:false,setShowHelp:vi.fn()})}))
vi.mock('../components/shared/ProGate',()=>({default:()=>null}))
vi.mock('../components/notifications/AlertBell',()=>({default:()=>null}))
vi.mock('../components/printers/EmergencyStop',()=>({default:()=>null}))
vi.mock('../components/shared/UpgradeBanner',()=>({default:()=>null}))
vi.mock('../components/shared/GlobalSearch',()=>({default:()=>null}))
vi.mock('../pages/dashboard/Dashboard',()=>({default:()=><h1>Dashboard page</h1>}))
vi.mock('../pages/jobs/Timeline',()=>({default:()=>null}))
vi.mock('../pages/jobs/Jobs',()=>({default:()=>null}))
vi.mock('../pages/printers/Printers',()=>({default:()=>null}))
vi.mock('../pages/printers/PrinterDetail',()=>({default:()=>null}))
vi.mock('../pages/models/Models',()=>({default:()=>null}))
vi.mock('../pages/orders/Calculator',()=>({default:()=>null}))
vi.mock('../pages/analytics/Analytics',()=>({default:()=>null}))
vi.mock('../pages/analytics/Utilization',()=>({default:()=>null}))
vi.mock('../pages/admin/Settings',()=>({default:()=>null}))
vi.mock('../pages/inventory/Spools',()=>({default:()=>null}))
vi.mock('../pages/inventory/Consumables',()=>({default:()=>null}))
vi.mock('../pages/jobs/Upload',()=>({default:()=>null}))
vi.mock('../pages/auth/Login',()=>({default:()=>null}))
vi.mock('../pages/auth/Setup',()=>({default:()=>null}))
vi.mock('../pages/printers/Maintenance',()=>({default:()=>null}))
vi.mock('../pages/printers/Cameras',()=>({default:()=>null}))
vi.mock('../pages/printers/CameraDetail',()=>({default:()=>null}))
vi.mock('../pages/dashboard/TVDashboard',()=>({default:()=>null}))
vi.mock('../pages/orders/Products',()=>({default:()=>null}))
vi.mock('../pages/orders/Orders',()=>({default:()=>null}))
vi.mock('../pages/notifications/Alerts',()=>({default:()=>null}))
vi.mock('../pages/vision/Detections',()=>({default:()=>null}))
vi.mock('../pages/analytics/EducationReports',()=>({default:()=>null}))
vi.mock('../pages/admin/AuditLogs',()=>({default:()=>null}))
vi.mock('../pages/archives/Timelapses',()=>({default:()=>null}))
vi.mock('../pages/dashboard/Overlay',()=>({default:()=>null}))
vi.mock('../pages/auth/ResetPassword',()=>({default:()=>null}))
vi.mock('../pages/archives/Archives',()=>({default:()=>null}))
vi.mock('../pages/analytics/PrintLog',()=>({default:()=>null}))
vi.mock('../pages/models/Projects',()=>({default:()=>null}))
vi.mock('../pages/models/Profiles',()=>({default:()=>null}))
vi.mock('../pages/education/EducationWorkbench',()=>({default:()=>null}))
vi.mock('../hooks/useWebSocket',()=>({default:()=>null}))
vi.mock('../components/shared/KeyboardShortcutsModal',()=>({default:()=>null}))
vi.mock('../components/layout/MobileHeader',()=>({default:()=>null}))
vi.mock('../components/ui/MobileBottomNav',()=>({default:()=>null}))
vi.mock('../components/layout/ThemeToggle',()=>({default:()=>null}))
vi.mock('../components/auth/ProtectedRoute',()=>({default:({children}:any)=><>{children}</>}))
vi.mock('../components/printers/CameraPipProvider',()=>({default:({children}:any)=><>{children}</>}))
vi.mock('../components/layout/NotFound',()=>({default:()=>null}))
vi.mock('../components/admin/BackupRestore',()=>({default:()=>null}))
vi.mock('../components/admin/TroubleshootingPanel',()=>({default:()=>null}))
vi.mock('../components/admin/DataRetentionSettings',()=>({default:()=>null}))
vi.mock('../components/admin/TimelapseFrames',()=>({default:()=>null}))
vi.mock('../components/admin/TimelapseArchive',()=>({default:()=>null}))
vi.mock('../components/admin/LibraryFolders',()=>({default:()=>null}))
vi.mock('../components/admin/ReportScheduleManager',()=>({default:()=>null}))
vi.mock('../components/admin/ChargebackReport',()=>({default:()=>null}))
beforeEach(()=>{state.access=true;vi.stubGlobal('__APP_VERSION__','synthetic');vi.stubGlobal('matchMedia',vi.fn().mockReturnValue({matches:false}))})
afterEach(()=>{cleanup();vi.clearAllMocks();vi.unstubAllGlobals()})
function client(children:React.ReactNode,path='/'){const c=new QueryClient({defaultOptions:{queries:{retry:false}}});return render(<QueryClientProvider client={c}><MemoryRouter initialEntries={[path]}>{children}</MemoryRouter></QueryClientProvider>)}
test('F12-12.7-01 actual shell skip link targets focusable main content',async()=>{
 client(<App/>);await screen.findByRole('heading',{name:'Dashboard page'});const link=screen.getByRole('link',{name:'Skip to content'})
 expect(link).toHaveAttribute('href','#main-content');const main=screen.getByRole('main');expect(main).toHaveAttribute('id','main-content');expect(main).toHaveAttribute('tabindex','-1')
 main.focus();expect(main).toHaveFocus()
})
test('F12-12.7-02 actual shell exposes navigation, main, named global-actions toolbar and live status',async()=>{
 client(<App/>);await screen.findByRole('heading',{name:'Dashboard page'});expect(screen.getAllByRole('navigation').some(element=>element.tagName==='ASIDE')).toBe(true);expect(screen.getByRole('main')).toBeInTheDocument();expect(screen.getByRole('toolbar',{name:'Global actions'})).toBeInTheDocument();expect(document.getElementById('sr-status')).toHaveAttribute('aria-live','polite')
})
test('F12-12.7-04 Modal exposes named modal dialog semantics',()=>{
 render(<Modal isOpen onClose={vi.fn()} title='Synthetic semantic dialog'><button>Inside</button></Modal>)
 expect(screen.getByRole('dialog',{name:'Synthetic semantic dialog'})).toHaveAttribute('aria-modal','true')
})
test('F12-12.7-06 actual Jobs table headers associate columns and retain sort callback',()=>{
 const sort=vi.fn();render(<table><JobTableHeader sortField='item_name' sortDirection='asc' onSort={sort} allSelected={false} onSelectAll={vi.fn()}/></table>)
 for(const header of screen.getAllByRole('columnheader'))expect(header).toHaveAttribute('scope','col')
 fireEvent.click(screen.getByRole('columnheader',{name:'Item'}));expect(sort).toHaveBeenCalledExactlyOnceWith('item_name')
})
test.each([[45,45],[140,100]])('F12-12.7-07 ProgressBar %s exposes bounded progress semantics', (value,expected)=>{
 render(<ProgressBar value={value}/>);const bar=screen.getByRole('progressbar');expect(bar).toHaveAttribute('aria-valuenow',String(expected));expect(bar).toHaveAttribute('aria-valuemin','0');expect(bar).toHaveAttribute('aria-valuemax','100')
})
test('F16-16.9-01 ordinary SystemTab offers diagnostic ZIP action',()=>{
 client(<SystemTab/>,'/settings')
 expect(screen.queryByRole('button',{name:/download.*(?:diagnostic|support).*zip|download support bundle|diagnostic zip/i})).toBeInTheDocument()
})
test('F16-16.9-01 actual Settings RoleGate blocks denied page without mounting SystemTab',()=>{
 state.access=false;client(<Routes><Route path='/settings' element={<RoleGate page='settings'><SystemTab/></RoleGate>}/><Route path='/' element={<h1>Synthetic Dashboard</h1>}/></Routes>,'/settings')
 expect(screen.getByRole('heading',{name:'Synthetic Dashboard'})).toBeInTheDocument();expect(screen.queryByText('Privacy & Data')).not.toBeInTheDocument();expect(state.download).not.toHaveBeenCalled()
})

test('support bundle refuses duplicate requests while pending and reports a retryable failure',async()=>{
 let reject!:(reason:Error)=>void
 state.download.mockImplementationOnce(()=>new Promise((_,no)=>{reject=no}))
 client(<SystemTab/>,'/settings')
 fireEvent.click(screen.getByRole('button',{name:'Download support bundle'}))
 const pending=screen.getByRole('button',{name:'Preparing support bundle...'})
 expect(pending).toBeDisabled();fireEvent.click(pending)
 expect(state.download).toHaveBeenCalledOnce()
 reject(new Error('Synthetic generation failed'))
 await screen.findByRole('alert');expect(screen.getByRole('alert')).toHaveTextContent('Synthetic generation failed')
 state.download.mockResolvedValueOnce(undefined)
 fireEvent.click(screen.getByRole('button',{name:'Download support bundle'}))
 await waitFor(()=>expect(state.download).toHaveBeenCalledTimes(2))
 await waitFor(()=>expect(screen.queryByRole('alert')).not.toBeInTheDocument())
})

test('the enrolled user lands on the first shell control after a full-document handoff', async () => {
  const previous = window.history.state
  window.history.replaceState({mfaCompletion: 'enrolled'}, '')
  try {
    const queryClient = new QueryClient({defaultOptions: {queries: {retry: false}}})
    render(<QueryClientProvider client={queryClient}><BrowserRouter><App /></BrowserRouter></QueryClientProvider>)
    await screen.findByRole('heading', {name: 'Dashboard page'})
    expect(screen.getByRole('link', {name: 'Skip to content'})).toHaveFocus()
    expect(window.history.state?.mfaCompletion).toBeUndefined()
  } finally {
    window.history.replaceState(previous, '')
  }
})
