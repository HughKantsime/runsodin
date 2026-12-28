import {afterEach,expect,test,vi} from 'vitest'
import {alerts} from './notifications'
vi.mock('../permissions',()=>({clearSensitiveBrowserState:vi.fn(async()=>{})}))
afterEach(()=>vi.unstubAllGlobals())
test('actual client 401 cannot produce a confirmed deletion',async()=>{
 vi.stubGlobal('fetch',vi.fn(async()=>({status:401,ok:false})))
 await expect(alerts.remove(701)).rejects.toThrow('Deletion was not confirmed')
})
test('only exact server success receipt confirms deletion',async()=>{
 vi.stubGlobal('fetch',vi.fn(async()=>({status:200,ok:true,json:async()=>({status:'ok',alert_id:702})})))
 await expect(alerts.remove(701)).rejects.toThrow('Deletion was not confirmed')
 vi.stubGlobal('fetch',vi.fn(async()=>({status:200,ok:true,json:async()=>({status:'ok',alert_id:701})})))
 await expect(alerts.remove(701)).resolves.toEqual({status:'ok',alert_id:701})
})

test('sends the alert cursor without parsing or rounding its timestamp', async () => {
 const fetch = vi.fn(async (_input: RequestInfo | URL) => new Response('[]'))
 vi.stubGlobal('fetch', fetch)
 const before_created_at = '2026-12-01T10:00:00.000001+00:00'
 await alerts.list({limit: 25, before_created_at, before_id: 80})
 const url = new URL(String(fetch.mock.calls[0][0]), 'https://example.test')
 expect(Object.fromEntries(url.searchParams)).toEqual({limit: '25', before_created_at, before_id: '80'})
})

test('passes the list abort signal to fetch', async () => {
 const fetch = vi.fn(async () => new Response('[]'))
 vi.stubGlobal('fetch', fetch)
 const {signal} = new AbortController()
 await alerts.list({limit: 25}, signal)
 expect(fetch).toHaveBeenCalledWith(expect.stringContaining('/alerts?limit=25'), expect.objectContaining({signal}))
})
