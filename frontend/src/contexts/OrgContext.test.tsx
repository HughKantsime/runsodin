import { beforeEach, afterEach, test, expect, vi } from 'vitest'
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import LicenseContext, { useLicense } from '../LicenseContext'
import { OrgProvider, useOrg } from './OrgContext'
let client:QueryClient
function Consumer(){const org=useOrg();return <><output data-testid="context">{JSON.stringify({orgId:org.orgId,orgName:org.orgName,isAdmin:org.isAdmin,orgs:org.orgs,loading:org.loading})}</output><button onClick={()=>org.switchOrg(1)}>Select one</button><button onClick={()=>org.switchOrg(999)}>Select invalid</button></>}
function Harness({ loading = false, loadError = false, features = ['user_groups'] }) {
  const license = { ...useLicense(), loading, loadError, features, hasFeature: (name: string) => features.includes(name) }
  return <QueryClientProvider client={client}>
    <LicenseContext.Provider value={license}><OrgProvider><Consumer/></OrgProvider></LicenseContext.Provider>
  </QueryClientProvider>
}
const context=()=>JSON.parse(screen.getByTestId('context').textContent!)
beforeEach(()=>{client=new QueryClient({defaultOptions:{queries:{retry:false}}});client.setQueryData(['auth','me'],{id:3,role:'admin',group_id:null});vi.stubGlobal('fetch',vi.fn(async()=>({ok:true,json:async()=>[{id:1,name:'Synthetic one'},{id:2,name:'Synthetic two'}]})))})
afterEach(()=>{client.clear();vi.unstubAllGlobals()})
test('known superadmin selection rejects unavailable organizations',async()=>{render(<Harness/>);await waitFor(()=>expect(context().loading).toBe(false));fireEvent.click(screen.getByRole('button',{name:'Select one'}));expect(context().orgId).toBe(1);fireEvent.click(screen.getByRole('button',{name:'Select invalid'}));expect(context().orgId).toBe(1)})
test('new account resets old selected org and tenant cannot select foreign org',async()=>{
 render(<Harness/>);await waitFor(()=>expect(context().loading).toBe(false));fireEvent.click(screen.getByRole('button',{name:'Select one'}))
 await act(async()=>{client.setQueryData(['auth','me'],{id:4,role:'viewer',group_id:2})});await waitFor(()=>expect(context()).toMatchObject({orgId:2,isAdmin:false}));fireEvent.click(screen.getByRole('button',{name:'Select one'}));expect(context().orgId).toBe(2)
})
test('late previous-account org response cannot replace new context',async()=>{
 let resolve:any;let signal:AbortSignal
 vi.stubGlobal('fetch',vi.fn((_url,options)=>{signal=options.signal;return new Promise(done=>{resolve=done})}))
 render(<Harness/>);await waitFor(()=>expect(fetch).toHaveBeenCalled())
 await act(async()=>{client.setQueryData(['auth','me'],{id:4,role:'viewer',group_id:2})});await waitFor(()=>expect(signal!.aborted).toBe(true))
 await act(async()=>{resolve({ok:true,json:async()=>[{id:1,name:'Synthetic old organization'}]})});expect(context()).toMatchObject({orgId:2,isAdmin:false,orgName:null})
})
test('unknown principal does not request or expose orgs',()=>{client.setQueryData(['auth','me'],null);render(<Harness/>);expect(context()).toMatchObject({orgId:null,isAdmin:false});expect(fetch).not.toHaveBeenCalled()})

function expectOneOrgRequest() {
  expect(fetch).toHaveBeenCalledTimes(1)
  expect(fetch).toHaveBeenCalledWith('/api/orgs', expect.objectContaining({ credentials: 'include' }))
}

test('an admin without user_groups stays an admin without requesting organizations', () => {
  render(<Harness features={[]} />)
  expect(fetch).not.toHaveBeenCalled()
  expect(context()).toMatchObject({ isAdmin: true, orgs: [], loading: false })
})

test('an admin with user_groups receives organizations once', async () => {
  const { rerender } = render(<Harness />)
  await waitFor(() => expect(context().loading).toBe(false))
  expect(context().orgs).toEqual([{ id: 1, name: 'Synthetic one' }, { id: 2, name: 'Synthetic two' }])
  rerender(<Harness />)
  expectOneOrgRequest()
})

test('an admin with user_groups keeps the selected organization through license refresh failure and recovery', async () => {
  const { rerender } = render(<Harness />)
  await waitFor(() => expect(context().orgs).toHaveLength(2))
  fireEvent.click(screen.getByRole('button', { name: 'Select one' }))
  expect(context().orgId).toBe(1)

  for (const loadError of [true, false]) {
    rerender(<Harness loadError={loadError} />)
    expect.soft(context()).toMatchObject({ orgId: 1, orgName: 'Synthetic one', loading: false })
    expect.soft(fetch).toHaveBeenCalledTimes(1)
  }
})

test('an admin waits for the license before requesting organizations with user_groups', async () => {
  const { rerender } = render(<Harness loading features={[]} />)
  expect(fetch).not.toHaveBeenCalled()
  expect(context()).toMatchObject({ orgId: null, isAdmin: true, loading: true })
  rerender(<Harness />)
  await waitFor(() => expect(context().loading).toBe(false))
  expectOneOrgRequest()
})

test('a license that loads without user_groups never triggers an organization request', () => {
  const { rerender } = render(<Harness loading features={[]} />)
  expect(fetch).not.toHaveBeenCalled()
  expect(context().loading).toBe(true)
  rerender(<Harness features={[]} />)
  expect(fetch).not.toHaveBeenCalled()
  expect(context()).toMatchObject({ isAdmin: true, orgs: [], loading: false })
})

test('a license load error leaves the organization decision to the server', async () => {
  render(<Harness loadError features={[]} />)
  await waitFor(() => expect(context().loading).toBe(false))
  expectOneOrgRequest()
})

test('gaining user_groups on refresh requests organizations for the same admin', async () => {
  const { rerender } = render(<Harness features={[]} />)
  expect(fetch).not.toHaveBeenCalled()
  rerender(<Harness />)
  await waitFor(() => expect(context().orgs).toHaveLength(2))
  expectOneOrgRequest()
})

test.each([
  { role: 'viewer', group_id: null },
  { role: 'admin', group_id: 2 },
])('$role with group_id $group_id does not request organizations', ({ role, group_id }) => {
  client.setQueryData(['auth', 'me'], { id: 3, role, group_id })
  render(<Harness />)
  expect(fetch).not.toHaveBeenCalled()
  expect(context()).toMatchObject({ orgId: group_id, isAdmin: false, loading: false })
})
