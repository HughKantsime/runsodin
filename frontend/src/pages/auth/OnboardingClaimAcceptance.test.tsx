import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import Setup, { defaultSlotCount } from './Setup'
import coverage from '../../utils/bambuModels.json'
import Settings from '../admin/Settings'
const api=vi.hoisted(()=>({refresh:vi.fn(),clear:vi.fn(),discover:vi.fn(),completeOK:true,branding:true}))
vi.mock('../../permissions',()=>({refreshPermissions:api.refresh,clearSensitiveBrowserState:api.clear,getCurrentUser:()=>({id:1,role:'admin'}),canDo:(action:string)=>action==='printers.add'}))
// F22-22.1-06: the instance (farm) name is Pro branding; api.branding toggles the entitlement.
vi.mock('../../LicenseContext',()=>({useLicense:()=>({isPro:api.branding,hasFeature:(feature:string)=>api.branding&&feature==='branding'})}))
vi.mock('../../api',()=>({printers:{discoverMoonraker:api.discover},pricingConfig:{get:vi.fn().mockResolvedValue({ui_mode:'advanced'})}}))
vi.mock('../admin/Admin', () => ({ default: () => <div>Users boundary</div> }))
vi.mock('../admin/Permissions', () => ({ default: () => <div>Permissions boundary</div> }))
vi.mock('../admin/Branding', () => ({ default: () => <div>Branding boundary</div> }))
vi.mock('../../components/admin/OIDCSettings', () => ({ default: () => <div>OIDC boundary</div> }))
vi.mock('../../components/admin/WebhookSettings', () => ({ default: () => <div>Integrations boundary</div> }))
vi.mock('../../components/admin/GroupManager', () => ({ default: () => <div>Groups boundary</div> }))
vi.mock('../../components/auth/MFASetup', () => ({ default: () => <div>MFA boundary</div> }))
vi.mock('../../components/auth/APITokenManager', () => ({ default: () => <div>Tokens boundary</div> }))
vi.mock('../../components/auth/SessionManager', () => ({ default: () => <div>Sessions boundary</div> }))
vi.mock('../../components/admin/QuotaManager', () => ({ default: () => <div>Quotas boundary</div> }))
vi.mock('../../components/admin/IPAllowlistSettings', () => ({ default: () => <div>Allowlist boundary</div> }))
vi.mock('../../components/admin/OrgManager', () => ({ default: () => <div>Organizations boundary</div> }))
vi.mock('../../components/admin/LogViewer', () => ({ default: () => <div>Logs boundary</div> }))
vi.mock('../../components/admin/NotificationsTab', () => ({ default: () => <div>Notifications boundary</div> }))
vi.mock('../../components/admin/VisionSettingsTab', () => ({ default: () => <div>Vigil boundary</div> }))
vi.mock('../../components/admin/SystemTab', () => ({ default: () => <div>System boundary</div> }))
vi.mock('../../components/admin/LicenseTab', () => ({ default: () => <div>License boundary</div> }))
vi.mock('../../components/admin/GeneralTab',()=>({default:()=>null}))
beforeEach(()=>{
 api.completeOK=true;api.branding=true;api.refresh.mockResolvedValue({page_access:{}})
 vi.stubGlobal('fetch',vi.fn(async(url:unknown)=>({ok:String(url)==='/api/setup/complete'?api.completeOK:true,status:api.completeOK?200:500,json:async()=>String(url)==='/api/setup/network'?{detected_ip:'192.0.2.10'}:{access_token:'synthetic-test-authority'}})))
})
afterEach(()=>{cleanup();vi.clearAllMocks();vi.unstubAllGlobals()})
// The wizard asks /api/setup/status once when it opens (to resume a claimed install); that read is not a setup request.
const sent=()=>vi.mocked(fetch).mock.calls.filter(([url])=>url!=='/api/setup/status')
function mount(){render(<MemoryRouter initialEntries={['/setup']}><Routes><Route path='/setup' element={<Setup/>}/><Route path='/' element={<h1>Synthetic Dashboard</h1>}/></Routes></MemoryRouter>)}
async function admin(){
 fireEvent.click(screen.getByRole('button',{name:'Get Started'}))
 fireEvent.change(screen.getByPlaceholderText('admin'),{target:{value:' synthetic-admin '}})
 fireEvent.change(screen.getByPlaceholderText('you@example.com'),{target:{value:' synthetic@example.invalid '}})
 fireEvent.change(screen.getByPlaceholderText('Min 8 characters (uppercase, lowercase, number)'),{target:{value:'Synthetic123'}})
 fireEvent.change(screen.getByPlaceholderText('Repeat password'),{target:{value:'Synthetic123'}})
 if(api.branding)fireEvent.change(screen.getByPlaceholderText('O.D.I.N.'),{target:{value:'Synthetic farm'}})
 fireEvent.click(screen.getByRole('button',{name:'Create Account'}))
 await screen.findByRole('heading',{name:'Pick a Tier'})
}
async function ready(){await admin();fireEvent.click(screen.getByText('Community (free)'));fireEvent.click(screen.getByRole('button',{name:'Start with Community'}));expect(screen.getByRole('heading',{name:'Add a Printer'})).toBeInTheDocument();fireEvent.click(screen.getByRole('button',{name:/Skip.*add printers later/}));await screen.findByRole('heading',{name:'Network Configuration'});fireEvent.click(screen.getByRole('button',{name:'Skip',exact:true}));expect(screen.getByRole('heading',{name:"You're all set!"})).toBeInTheDocument()}
test('F22-22.1-06 required admin fields block requests; Back returns welcome',()=>{
 mount();fireEvent.click(screen.getByRole('button',{name:'Get Started'}));fireEvent.click(screen.getByRole('button',{name:'Create Account'}))
 expect(screen.getByText('Username is required')).toBeInTheDocument();expect(sent()).toEqual([])
 fireEvent.click(screen.getByRole('button',{name:'Back'}));expect(screen.getByRole('heading',{name:'Welcome to O.D.I.N.'})).toBeInTheDocument()
})
test('F22-22.1-06 successful account request preserves farm name and establishes cookie login',async()=>{
 mount();await admin()
 const calls=sent()
 expect(JSON.parse(String(calls[0][1]?.body))).toEqual({username:'synthetic-admin',email:'synthetic@example.invalid',password:'Synthetic123',site_name:'Synthetic farm'})
 expect(calls[1][0]).toBe('/api/auth/login');expect(calls[1][1]?.credentials).toBe('include');expect(api.refresh).toHaveBeenCalledOnce()
})
test('F22-22.1-06 Community flow skips physical printer and network, sends completion and navigates',async()=>{
 mount();await ready();fireEvent.click(screen.getByRole('button',{name:'Open Dashboard'}));await screen.findByRole('heading',{name:'Synthetic Dashboard'})
 expect(vi.mocked(fetch).mock.calls.some(([url])=>url==='/api/setup/printer'||url==='/api/setup/test-printer')).toBe(false)
 expect(fetch).toHaveBeenCalledWith('/api/setup/complete',expect.objectContaining({method:'POST',credentials:'include'}))
})
test('F22-22.1-06 below Pro the farm-name field is disabled with a Pro note and no name is sent',async()=>{
 api.branding=false;mount();fireEvent.click(screen.getByRole('button',{name:'Get Started'}))
 const field=screen.getByRole('textbox',{name:'Instance Name'})
 expect(field).toBeDisabled();expect(field).toHaveValue('O.D.I.N.')
 expect(screen.getByText(/Pro feature: a custom instance name needs a Pro license/)).toBeInTheDocument()
 cleanup();mount();await admin()
 expect(JSON.parse(String(sent()[0][1]?.body))).toEqual({username:'synthetic-admin',email:'synthetic@example.invalid',password:'Synthetic123'})
})
test('F22-22.1-06 farm name is saved with Admin before the documented Tier step',async()=>{
 mount();await admin()
 expect(screen.getByRole('heading',{name:'Pick a Tier'})).toBeInTheDocument()
 expect(JSON.parse(String(sent()[0][1]?.body)).site_name).toBe('Synthetic farm')
})
test('F22-22.1-06 rejected completion does not enter dashboard as completed',async()=>{
 mount();await ready();api.completeOK=false;fireEvent.click(screen.getByRole('button',{name:'Open Dashboard'}))
 await waitFor(()=>expect(fetch).toHaveBeenCalledWith('/api/setup/complete',expect.anything()))
 await screen.findByText('Could not confirm setup completion. Please try again.')
 expect(screen.queryByRole('heading',{name:'Synthetic Dashboard'})).not.toBeInTheDocument()
})
test('F22-22.6-04 real Settings header exposes contextual documentation link',()=>{
 const client=new QueryClient({defaultOptions:{queries:{retry:false}}})
 render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/settings']}><Settings/></MemoryRouter></QueryClientProvider>)
 const link=screen.getByTitle('Settings')
 expect(link).toHaveAttribute('href','https://docs.runsodin.com/configuration/settings');expect(link).toHaveAttribute('target','_blank');expect(link).toHaveAttribute('rel','noopener noreferrer')
})

test('completion saved but refresh null retries permissions without repeating completion POST',async()=>{
 mount();await ready();api.refresh.mockResolvedValueOnce(null).mockResolvedValueOnce({page_access:{}})
 fireEvent.click(screen.getByRole('button',{name:'Open Dashboard'}))
 await screen.findByText('Setup is saved, but permissions could not be loaded. Please try again.')
 expect(screen.queryByRole('heading',{name:'Synthetic Dashboard'})).not.toBeInTheDocument()
 fireEvent.click(screen.getByRole('button',{name:'Open Dashboard'}))
 await screen.findByRole('heading',{name:'Synthetic Dashboard'})
 expect(vi.mocked(fetch).mock.calls.filter(([url])=>url==='/api/setup/complete')).toHaveLength(1)
})
test.each([false,true])('lost completion response requires explicit persisted status %s',async complete=>{
 mount();await ready();const original=vi.mocked(fetch).getMockImplementation()!
 vi.mocked(fetch).mockImplementation(async(url,opts)=>{
  if(url==='/api/setup/complete')throw new Error('Synthetic lost response')
  if(url==='/api/setup/status')return {ok:true,json:async()=>({is_complete:complete})} as Response
  return original(url,opts)
 })
 fireEvent.click(screen.getByRole('button',{name:'Open Dashboard'}))
 if(complete)await screen.findByRole('heading',{name:'Synthetic Dashboard'})
 else {await screen.findByText('Could not confirm setup completion. Please try again.');expect(screen.queryByRole('heading',{name:'Synthetic Dashboard'})).not.toBeInTheDocument()}
})
test('pending completion prevents duplicate clicks until confirmed',async()=>{
 mount();await ready();let resolve!:(value:Response)=>void
 const original=vi.mocked(fetch).getMockImplementation()!
 vi.mocked(fetch).mockImplementation((url,opts)=>url==='/api/setup/complete'?new Promise(done=>{resolve=done}):original(url,opts))
 fireEvent.click(screen.getByRole('button',{name:'Open Dashboard'}))
 const pending=screen.getByRole('button',{name:'Opening Dashboard...'})
 expect(pending).toBeDisabled();fireEvent.click(pending)
 expect(vi.mocked(fetch).mock.calls.filter(([url])=>url==='/api/setup/complete')).toHaveLength(1)
 resolve({ok:true} as Response);await screen.findByRole('heading',{name:'Synthetic Dashboard'})
})

test('wizard sends the backend PrusaLink schema for both connection test and creation', async () => {
 const { default: payload } = await import('../../../../tests/fixtures/setup_prusalink_payload.json')
 mount(); await admin()
 fireEvent.click(screen.getByText('Community (free)'))
 fireEvent.click(screen.getByRole('button',{name:'Start with Community'}))
 fireEvent.click(screen.getByRole('button',{name:'Prusa',exact:true}))
 fireEvent.change(screen.getByRole('combobox'),{target:{value:'MK4'}})
 fireEvent.change(screen.getByPlaceholderText('e.g. X1C - Left Shelf'),{target:{value:payload.name}})
 fireEvent.change(screen.getByPlaceholderText('192.168.1.100'),{target:{value:payload.api_host}})
 const key = screen.getByLabelText('PrusaLink API Key')
 expect(key).toHaveAttribute('type','password')
 fireEvent.change(key,{target:{value:payload.api_key}})
 fireEvent.click(screen.getByRole('button',{name:'Test Connection'}))
 await waitFor(()=>expect(fetch).toHaveBeenCalledWith('/api/printers/test-connection',expect.objectContaining({method:'POST',credentials:'include'})))
 expect(JSON.parse(String(vi.mocked(fetch).mock.calls.find(([url])=>url==='/api/printers/test-connection')![1]?.body))).toEqual({api_type:payload.api_type,api_host:payload.api_host,api_key:payload.api_key,serial:null,access_code:null})
 expect(vi.mocked(fetch).mock.calls.some(([url])=>url==='/api/setup/test-printer')).toBe(false)
 fireEvent.click(screen.getByRole('button',{name:'Add Printer',exact:true}))
 await waitFor(()=>expect(fetch).toHaveBeenCalledWith('/api/setup/printer',expect.objectContaining({body:JSON.stringify(payload)})))
})

test('wizard packs Bambu credentials for creation and keeps separate probe credentials', async () => {
 mount(); await admin()
 fireEvent.click(screen.getByText('Community (free)'))
 fireEvent.click(screen.getByRole('button',{name:'Start with Community'}))
 fireEvent.change(screen.getByPlaceholderText('e.g. X1C - Left Shelf'),{target:{value:'Fixture Bambu'}})
 fireEvent.change(screen.getByPlaceholderText('192.168.1.100'),{target:{value:'192.0.2.45'}})
 fireEvent.change(screen.getByPlaceholderText('From printer settings or Bambu app'),{target:{value:'FIXTURE-SERIAL'}})
 fireEvent.change(screen.getByPlaceholderText('8-character code from printer'),{target:{value:'fixture-code'}})
 fireEvent.click(screen.getByRole('button',{name:'Test Connection'}))
 await waitFor(()=>expect(fetch).toHaveBeenCalledWith('/api/printers/test-connection',expect.objectContaining({body:expect.any(String)})))
 fireEvent.click(screen.getByRole('button',{name:'Add Printer',exact:true}))
 await waitFor(()=>expect(fetch).toHaveBeenCalledWith('/api/setup/printer',expect.objectContaining({body:expect.any(String)})))
 const probe=vi.mocked(fetch).mock.calls.find(([url])=>url==='/api/printers/test-connection')!
 expect(JSON.parse(String(probe[1]?.body))).toEqual({api_type:'bambu',api_host:'192.0.2.45',serial:'FIXTURE-SERIAL',access_code:'fixture-code'})
 const created=vi.mocked(fetch).mock.calls.find(([url])=>url==='/api/setup/printer')!
 expect(JSON.parse(String(created[1]?.body))).toMatchObject({api_type:'bambu',api_host:'192.0.2.45',api_key:'FIXTURE-SERIAL|fixture-code',serial:'FIXTURE-SERIAL',access_code:'fixture-code'})
})

test.each([4, 8, 0, 5, 9])('wizard shows both tray counts and saves the standard count when it reports %i', async standard => {
 mount(); await admin()
 fireEvent.click(screen.getByText('Community (free)'))
 fireEvent.click(screen.getByRole('button',{name:'Start with Community'}))
 fireEvent.change(screen.getByPlaceholderText('e.g. X1C - Left Shelf'),{target:{value:'Fixture Bambu'}})
 fireEvent.change(screen.getByPlaceholderText('192.168.1.100'),{target:{value:'192.0.2.45'}})
 fireEvent.change(screen.getByPlaceholderText('From printer settings or Bambu app'),{target:{value:'FIXTURE-SERIAL'}})
 fireEvent.change(screen.getByPlaceholderText('8-character code from printer'),{target:{value:'fixture-code'}})
 const previousFetch = vi.mocked(fetch).getMockImplementation()!
 vi.mocked(fetch).mockImplementation(async (url, opts) => url === '/api/printers/test-connection'
   ? { ok: true, json: async () => ({ success: true, ams_slots: standard, ams_ht_slots: 1 }) } as Response
   : previousFetch(url, opts))
 fireEvent.click(screen.getByRole('button',{name:'Test Connection'}))
 expect(await screen.findByText(/^Connected!/)).toHaveTextContent(`${standard} AMS slots, 1 AMS HT`)
 fireEvent.change(screen.getByRole('option',{name:'H2D'}).closest('select')!,{target:{value:'H2D'}})
 fireEvent.click(screen.getByRole('button',{name:'Add Printer',exact:true}))
 await waitFor(()=>expect(fetch).toHaveBeenCalledWith('/api/setup/printer',expect.objectContaining({body:expect.any(String)})))
 const created=vi.mocked(fetch).mock.calls.find(([url])=>url==='/api/setup/printer')!
 expect(JSON.parse(String(created[1]?.body)).slot_count).toBe(standard === 8 ? 8 : 4)
})

test('a failed connection test shows its sentence and never renders the error object', async () => {
 mount(); await admin()
 fireEvent.click(screen.getByText('Community (free)'))
 fireEvent.click(screen.getByRole('button',{name:'Start with Community'}))
 fireEvent.change(screen.getByPlaceholderText('192.168.1.100'),{target:{value:'192.0.2.45'}})
 fireEvent.change(screen.getByPlaceholderText('From printer settings or Bambu app'),{target:{value:'FIXTURE-SERIAL'}})
 fireEvent.change(screen.getByPlaceholderText('8-character code from printer'),{target:{value:'fixture-code'}})
 const original=vi.mocked(fetch).getMockImplementation()!
 vi.mocked(fetch).mockImplementation(async(url,opts)=>url==='/api/printers/test-connection'
  ? {ok:false,status:403,json:async()=>({detail:'Not allowed here',error:{code:'permission_denied',detail:'Not allowed here',retriable:false}})} as Response
  : original(url,opts))
 fireEvent.click(screen.getByRole('button',{name:'Test Connection'}))
 expect(await screen.findByText(/^Not allowed here Check that ODIN and the printer are on the same network/)).toBeInTheDocument()
 expect(screen.getByRole('heading',{name:'Add a Printer'})).toBeInTheDocument()
 vi.mocked(fetch).mockImplementation(async(url,opts)=>url==='/api/printers/test-connection'
  ? {ok:true,status:200,json:async()=>({success:false,error:{code:'x',detail:'Printer refused',retriable:false}})} as Response
  : original(url,opts))
 fireEvent.click(screen.getByRole('button',{name:'Test Connection'}))
 expect(await screen.findByText(/^Printer refused /)).toBeInTheDocument()
})

test('reopening setup with an expired session waits for the purge before redirecting', async () => {
 const location = { href: '/setup' }
 vi.stubGlobal('location', location)
 vi.mocked(fetch).mockResolvedValueOnce(Response.json({ has_users: true, is_complete: false }))
  .mockResolvedValueOnce(new Response(null, { status: 401 }))
 let finish!: () => void
 api.clear.mockReturnValueOnce(new Promise<void>(resolve => { finish = resolve }))
 mount()
 await waitFor(() => expect(api.clear).toHaveBeenCalledOnce())
 expect(location.href).toBe('/setup')
 finish()
 await waitFor(() => expect(location.href).toBe('/login'))
})

test('reopening setup with a valid session also enables Klipper discovery', async () => {
 const original=vi.mocked(fetch).getMockImplementation()!
 vi.mocked(fetch).mockImplementation(async(url,opts)=>url==='/api/setup/status'
  ? {ok:true,status:200,json:async()=>({needs_setup:false,has_users:true,is_complete:false})} as Response
  : url==='/api/auth/me' ? {ok:true,status:200,json:async()=>({username:'synthetic-admin'})} as Response : original(url,opts))
 mount()
 expect(await screen.findByRole('heading',{name:'Pick a Tier'})).toBeInTheDocument()
 expect(screen.getByText('Try Pro free')).toBeInTheDocument()
 expect(vi.mocked(fetch).mock.calls.some(([url])=>url==='/api/setup/admin')).toBe(false)
 openKlipperSetup()
 expect(screen.getByRole('button', { name: 'Find Klipper printers on the network' })).toBeEnabled()
 expect(api.discover).not.toHaveBeenCalled()
})

function openKlipperSetup() {
 fireEvent.click(screen.getByText('Community (free)'))
 fireEvent.click(screen.getByRole('button', { name: 'Start with Community' }))
 expect(screen.queryByRole('button', { name: 'Find Klipper printers on the network' })).not.toBeInTheDocument()
 fireEvent.click(screen.getByRole('button', { name: 'Klipper' }))
}

test('signed-in setup scans on demand for Klipper and fills the address without adding a printer', async () => {
 api.discover.mockResolvedValue({ reason: null, printers: [{
  name: 'Fixture printer', ip: '192.168.50.13', port: 7125, address: '192.168.50.13:7125', confirmed: true,
 }] })
 mount(); await admin(); openKlipperSetup()
 expect(api.discover).not.toHaveBeenCalled()
 fireEvent.click(screen.getByRole('button', { name: 'Find Klipper printers on the network' }))
 fireEvent.click(await screen.findByRole('button', { name: /Fixture printer/ }))
 expect(screen.getByPlaceholderText('192.168.1.100')).toHaveValue('192.168.50.13:7125')
 expect(api.discover).toHaveBeenCalledOnce()
 expect(sent().some(([url]) => url === '/api/setup/printer')).toBe(false)
})

test.each(['login', 'permissions'])('setup hides discovery after a failed %s check', async failure => {
 if (failure === 'login') {
  const original = vi.mocked(fetch).getMockImplementation()!
  vi.mocked(fetch).mockImplementation((url, opts) => url === '/api/auth/login'
   ? Promise.resolve(new Response(null, { status: 401 })) : original(url, opts))
 } else {
  api.refresh.mockResolvedValueOnce(null)
 }
 mount(); await admin(); openKlipperSetup()
 expect(screen.queryByRole('button', { name: 'Find Klipper printers on the network' })).not.toBeInTheDocument()
 expect(screen.getByPlaceholderText('192.168.1.100')).toBeEnabled()
 expect(api.discover).not.toHaveBeenCalled()
})

test.each([
 ['unreachable',/^ODIN could not reach a printer at that address\. Check that the printer is on/],
 ['auth',/^The printer answered but did not accept the credentials\. Re-enter the access code/],
 ['not_this_type',/^Something answered at that address, but not as the printer type you chose\./],
 ['blocked_address',/^ODIN does not connect to that address\./],
 ['control_disabled',/Turn on LAN Only mode and Developer Mode/],
])('a failed connection test with reason %s says why and what to do, without the address or credentials', async (reason,sentence) => {
 mount(); await admin()
 fireEvent.click(screen.getByText('Community (free)'))
 fireEvent.click(screen.getByRole('button',{name:'Start with Community'}))
 fireEvent.change(screen.getByPlaceholderText('192.168.1.100'),{target:{value:'192.0.2.45'}})
 fireEvent.change(screen.getByPlaceholderText('From printer settings or Bambu app'),{target:{value:'FIXTURE-SERIAL'}})
 fireEvent.change(screen.getByPlaceholderText('8-character code from printer'),{target:{value:'fixture-code'}})
 const original=vi.mocked(fetch).getMockImplementation()!
 vi.mocked(fetch).mockImplementation(async(url,opts)=>url==='/api/printers/test-connection'
  ? {ok:true,status:200,json:async()=>({success:false,error:'Failed to connect. Check IP, serial, and access code.',reason})} as Response
  : original(url,opts))
 fireEvent.click(screen.getByRole('button',{name:'Test Connection'}))
 const message=await screen.findByTestId('connection-failure')
 expect(message).toHaveTextContent(sentence)
 expect(message.textContent).not.toMatch(/192\.0\.2\.45|FIXTURE-SERIAL|fixture-code|Failed to connect/)
 expect(screen.getByRole('heading',{name:'Add a Printer'})).toBeInTheDocument()
})

test.each([
 { models: [''], slots: 1 }, { models: ['XL'], slots: 5 }, { models: ['XL', ''], slots: 5 },
])('wizard keeps the Prusa slot default after selecting $models and probing', async ({ models, slots }) => {
 mount(); await admin()
 fireEvent.click(screen.getByText('Community (free)'))
 fireEvent.click(screen.getByRole('button',{name:'Start with Community'}))
 fireEvent.click(screen.getByRole('button',{name:'Prusa',exact:true}))
 for (const model of models) fireEvent.change(screen.getByRole('combobox'), { target: { value: model } })
 fireEvent.change(screen.getByPlaceholderText('e.g. X1C - Left Shelf'), { target: { value: 'Fixture Prusa' } })
 fireEvent.change(screen.getByPlaceholderText('192.168.1.100'), { target: { value: '192.0.2.45' } })
 const original = vi.mocked(fetch).getMockImplementation()!
 vi.mocked(fetch).mockImplementation(async (url, opts) => url === '/api/printers/test-connection'
   ? { ok: true, json: async () => ({ success: true, ams_slots: 8 }) } as Response : original(url, opts))
 fireEvent.click(screen.getByRole('button',{name:'Test Connection'}))
 await screen.findByText(/^Connected!/)
 fireEvent.click(screen.getByRole('button',{name:'Add Printer',exact:true}))
 await waitFor(() => expect(fetch).toHaveBeenCalledWith('/api/setup/printer', expect.anything()))
 const created = vi.mocked(fetch).mock.calls.find(([url]) => url === '/api/setup/printer')!
 expect(JSON.parse(String(created[1]?.body)).slot_count).toBe(slots)
})

test('a printer type without a setup model list defaults to four slots', () => {
 expect(defaultSlotCount('octoprint', '')).toBe(4)
})

test('offers H3C in Bambu setup', async () => {
 mount(); await admin()
 fireEvent.click(screen.getByText('Community (free)'))
 fireEvent.click(screen.getByRole('button', { name: 'Start with Community' }))
 const select = screen.getByRole('combobox')
 fireEvent.change(select, { target: { value: 'H3C' } })
 expect(select).toHaveValue('H3C')
 expect(screen.queryByTestId('experimental-opt-in')).not.toBeInTheDocument()
 expect(screen.queryByTestId('support-badge')).not.toBeInTheDocument()
 expect(defaultSlotCount('bambu', 'H3C')).toBe(9)
})

test('Setup lists every declared Bambu option in order with its original label and slot count', async () => {
  mount()
  await admin()
  fireEvent.click(screen.getByText('Community (free)'))
  fireEvent.click(screen.getByRole('button', { name: 'Start with Community' }))
  const menu = (await screen.findByRole('option', { name: 'Select model...' })).closest('select')!
  const options = Array.from(menu.options).slice(1)
  expect(options.map(option => [option.value, option.label, defaultSlotCount('bambu', option.value)]))
    .toEqual(coverage.map(({ model, label, slots }) => [model, label, slots]))
  fireEvent.change(screen.getByPlaceholderText('192.168.1.100'), { target: { value: '192.0.2.45' } })
  fireEvent.change(screen.getByPlaceholderText('From printer settings or Bambu app'), { target: { value: 'fixture' } })
  fireEvent.change(screen.getByPlaceholderText('8-character code from printer'), { target: { value: 'fixture' } })
  vi.mocked(fetch).mockResolvedValueOnce({ ok: true, json: async () => ({ success: true, ams_slots: 4 }) } as Response)
  fireEvent.click(screen.getByRole('button', { name: 'Test Connection' }))
  const connected = await screen.findByText(/^Connected!/)
  for (const { model, rack, slots } of coverage) {
    fireEvent.change(menu, { target: { value: model } })
    expect(connected).toHaveTextContent(rack ? `${slots} rack positions` : '4 AMS slots')
  }
})

test('recognizes a synthetic P3C in setup and explains monitoring', async () => {
  mount()
  await admin()
  fireEvent.click(screen.getByText('Community (free)'))
  fireEvent.click(screen.getByRole('button', { name: 'Start with Community' }))
  const menu = (await screen.findByRole('option', { name: 'P3C' })).closest('select')!
  fireEvent.change(menu, { target: { value: 'P3C' } })
  expect(defaultSlotCount('bambu', 'P3C')).toBe(7)
  expect(screen.getByText(/Experimental.*monitor the P3C.*cannot send prints/)).toBeInTheDocument()
})

test('setup follows the synthetic serial and replaces an inferred P3C on a new probe', async () => {
  mount()
  await admin()
  fireEvent.click(screen.getByText('Community (free)'))
  fireEvent.click(screen.getByRole('button', { name: 'Start with Community' }))
  const menu = screen.getByRole('combobox')
  const serial = screen.getByPlaceholderText('From printer settings or Bambu app')
  fireEvent.change(screen.getByPlaceholderText('192.168.1.100'), { target: { value: '192.0.2.45' } })
  fireEvent.change(screen.getByPlaceholderText('8-character code from printer'), { target: { value: 'fixture' } })
  fireEvent.change(menu, { target: { value: 'A1 Mini' } })
  fireEvent.change(serial, { target: { value: 'SYNTHETIC' } })
  expect(menu).toHaveValue('A1 Mini')
  fireEvent.change(serial, { target: { value: '331SYNTHETIC' } })
  expect(menu).toHaveValue('P3C')
  fireEvent.change(serial, { target: { value: 'SYNTHETIC2' } })
  expect(screen.queryByText(/monitor the P3C/)).toBeNull()
  for (const [model, ams_slots] of [['P3C', 7], ['H3C', 9]] as const) {
    vi.mocked(fetch).mockResolvedValueOnce({ ok: true, json: async () => ({ success: true, model, ams_slots }) } as Response)
    fireEvent.click(screen.getByRole('button', { name: 'Test Connection' }))
    expect(await screen.findByText(/^Connected!/)).toHaveTextContent(`${ams_slots} rack positions`)
    expect(menu).toHaveValue(model)
  }
  fireEvent.click(screen.getByRole('button', { name: 'Add Printer' }))
  await waitFor(() => expect(fetch).toHaveBeenCalledWith('/api/setup/printer', expect.anything()))
  const created = vi.mocked(fetch).mock.calls.find(([url]) => url === '/api/setup/printer')!
  expect(JSON.parse(String(created[1]?.body))).toMatchObject({ model: 'H3C', slot_count: 9 })
})

test('setup restores a chosen model and its slot default after a temporary rack serial', async () => {
  mount()
  await admin()
  fireEvent.click(screen.getByText('Community (free)'))
  fireEvent.click(screen.getByRole('button', { name: 'Start with Community' }))
  const menu = screen.getByRole('combobox')
  const serial = screen.getByPlaceholderText('From printer settings or Bambu app')
  fireEvent.change(menu, { target: { value: 'P1P' } })
  fireEvent.change(screen.getByPlaceholderText('192.168.1.100'), { target: { value: '192.0.2.45' } })
  fireEvent.change(screen.getByPlaceholderText('8-character code from printer'), { target: { value: 'fixture' } })
  fireEvent.change(serial, { target: { value: '331SYNTHETIC' } })
  fireEvent.change(serial, { target: { value: 'SYNTHETIC' } })
  expect(menu).toHaveValue('P1P')
  fireEvent.click(screen.getByRole('button', { name: 'Add Printer' }))
  await waitFor(() => expect(fetch).toHaveBeenCalledWith('/api/setup/printer', expect.anything()))
  const created = vi.mocked(fetch).mock.calls.find(([url]) => url === '/api/setup/printer')!
  expect(JSON.parse(String(created[1]?.body))).toMatchObject({ model: 'P1P', slot_count: 1 })
})

test('BASE setup keeps the first suggested name and chosen model through an ordinary probe', async () => {
  mount()
  await admin()
  fireEvent.click(screen.getByText('Community (free)'))
  fireEvent.click(screen.getByRole('button', { name: 'Start with Community' }))
  const menu = screen.getByRole('combobox')
  fireEvent.change(menu, { target: { value: 'P1S' } })
  fireEvent.change(menu, { target: { value: 'H3C' } })
  fireEvent.change(screen.getByPlaceholderText('192.168.1.100'), { target: { value: '192.0.2.45' } })
  fireEvent.change(screen.getByPlaceholderText('From printer settings or Bambu app'), { target: { value: 'fixture' } })
  fireEvent.change(screen.getByPlaceholderText('8-character code from printer'), { target: { value: 'fixture' } })
  vi.mocked(fetch).mockResolvedValueOnce({ ok: true, json: async () => ({ success: true, model: 'A1', ams_slots: 4 }) } as Response)
  fireEvent.click(screen.getByRole('button', { name: 'Test Connection' }))
  // BASE still displays the ordinary response if the host changes during the test.
  fireEvent.change(screen.getByPlaceholderText('192.168.1.100'), { target: { value: '192.0.2.46' } })
  await screen.findByText(/^Connected!/)
  fireEvent.click(screen.getByRole('button', { name: 'Add Printer' }))
  await waitFor(() => expect(fetch).toHaveBeenCalledWith('/api/setup/printer', expect.anything()))
  const created = vi.mocked(fetch).mock.calls.find(([url]) => url === '/api/setup/printer')!
  expect(JSON.parse(String(created[1]?.body))).toMatchObject({ name: 'P1S', model: 'H3C', slot_count: 9 })
})
