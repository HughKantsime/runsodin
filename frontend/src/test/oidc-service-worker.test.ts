// @vitest-environment node
import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'
import { expect, it, vi } from 'vitest'

function worker() {
  const source = readFileSync(new URL('../../public/sw.js', import.meta.url), 'utf8')
  const cacheName = source.match(/const CACHE_NAME = '([^']+)'/)![1]
  const listeners: Record<string, Function> = {}
  const cache = { addAll: vi.fn(), keys: vi.fn().mockResolvedValue([]), delete: vi.fn().mockResolvedValue(true), match: vi.fn(), put: vi.fn().mockResolvedValue(undefined) }
  const fetch = vi.fn()
  const caches = { keys: vi.fn().mockResolvedValue([cacheName]), open: vi.fn().mockResolvedValue(cache), delete: vi.fn() }
  const claim = vi.fn()
  runInNewContext(source, {
    URL, console: { log() {} }, caches, fetch, self: { skipWaiting: vi.fn(), addEventListener: (name: string, fn: Function) => { listeners[name] = fn }, clients: { claim } },
  })
  return { listeners, cache, caches, claim, fetch }
}
it.each(['de-abc123.js', 'Jobs-abc123.js'])('caches a requested chunk %s and serves it again offline', async file => {
  const { listeners, cache, fetch } = worker()
  const request = { url: `https://odin.test/assets/${file}`, method: 'GET' }
  const get = () => new Promise<Response>(resolve => listeners.fetch({ request, respondWith: resolve }))
  const online = new Response('export default {}')
  cache.match.mockResolvedValueOnce(undefined)
  fetch.mockResolvedValueOnce(online)
  expect(await get()).toBe(online)
  expect(cache.put).toHaveBeenCalledWith(request, expect.any(Response))
  const cached = cache.put.mock.calls[0][1]
  cache.match.mockResolvedValueOnce(cached)
  fetch.mockRejectedValueOnce(new Error('Offline'))
  expect(await get()).toBe(cached)
  expect(cache.match).toHaveBeenLastCalledWith(request)
})
it.each(['/index.html', '/api/jobs.js', '/?oidc_code=a', '/?oidc_code=', '/?error=x', '/login?oidc_code=a'])('bypasses cache for %s', path => {
  const { listeners, caches } = worker()
  const respondWith = vi.fn()
  listeners.fetch({ request: { url: `https://odin.test${path}`, method: 'GET' }, respondWith })
  expect(respondWith).not.toHaveBeenCalled()
  expect(caches.open).not.toHaveBeenCalled()
})
it('keeps the reload check out of the offline shell cache', () => {
  const { listeners, caches } = worker()
  const respondWith = vi.fn()
  listeners.fetch({ request: { url: 'https://odin.test/', method: 'GET', cache: 'no-store', redirect: 'error' }, respondWith })
  expect(respondWith).not.toHaveBeenCalled()
  expect(caches.open).not.toHaveBeenCalled()
})
it('purges legacy callback keys before claiming clients, retaining ordinary assets', async () => {
  const { listeners, cache, caches, claim } = worker()
  caches.keys.mockResolvedValue(['odin-old'])
  const callback = { url: 'https://odin.test/?oidc_code=synthetic' }
  cache.keys.mockResolvedValue([callback, { url: 'https://odin.test/' }])
  let activation!: Promise<void>
  listeners.activate({ waitUntil: (promise: Promise<void>) => { activation = promise } })
  await activation
  expect(cache.delete).toHaveBeenCalledExactlyOnceWith(callback)
  expect(caches.delete).toHaveBeenCalledExactlyOnceWith('odin-old')
  expect(claim).toHaveBeenCalledTimes(1)
  expect(cache.delete.mock.invocationCallOrder[0]).toBeLessThan(claim.mock.invocationCallOrder[0])
})

it('seeds only the entry assets and returns fresh HTML on reload or the cached shell offline', async () => {
  const { listeners, cache, fetch } = worker()
  const html = new Response('<script src="/assets/index-one.js"></script><link href="/assets/style.css">' +
    '<link rel="modulepreload" href="/assets/api-one.js"><script src="/api/private.js"></script>')
  fetch.mockResolvedValueOnce(html)
  let installed!: Promise<void>
  listeners.install({ waitUntil: (promise: Promise<void>) => { installed = promise } })
  await installed
  expect(cache.addAll).toHaveBeenCalledExactlyOnceWith(['/theme-init.js', '/assets/index-one.js', '/assets/style.css', '/assets/api-one.js'])
  expect(cache.put).toHaveBeenCalledWith('/', html)
  const request = { url: 'https://odin.test/', method: 'GET' }
  const get = () => new Promise<Response>(resolve => listeners.fetch({ request, respondWith: resolve }))
  cache.match.mockResolvedValue(html)
  const updated = new Response('new shell')
  fetch.mockResolvedValueOnce(updated)
  expect(await get()).toBe(updated)
  const cached = cache.put.mock.calls[1][1]
  cache.match.mockResolvedValue(cached)
  fetch.mockRejectedValueOnce(new Error('Offline'))
  expect(await get()).toBe(cached)
})
