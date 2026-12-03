import { afterEach, expect, it, vi } from 'vitest'
import { filaments } from './inventory'

afterEach(() => vi.unstubAllGlobals())
it('sends JSON Content-Type and session credentials for a File without a MIME type', async () => {
  const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify({ created: 1 }), { status: 200 }))
  vi.stubGlobal('fetch', fetch)
  const file = new File(['{}'], 'invented.json')
  expect(file.type).toBe('')
  await filaments.importBambu(file)
  expect(fetch).toHaveBeenCalledOnce()
  const [url, options] = fetch.mock.calls[0]
  expect(url).toBe('/api/filaments/import-bambu')
  expect(options.method).toBe('POST')
  expect(options.body).toBe(file)
  expect(options.credentials).toBe('include')
  expect(new Headers(options.headers).get('Content-Type')).toBe('application/json')
})

it('reads catalogue download availability from the server and sends the selected external id', async () => {
  const { openCatalogue } = await import('./inventory')
  const fetch = vi.fn()
    .mockResolvedValueOnce(new Response('{"loaded":false}', { headers: { 'X-Catalogue-Download-Allowed': 'false' } }))
    .mockResolvedValueOnce(new Response('{"loaded":false}', { headers: { 'X-Catalogue-Download-Allowed': 'true' } }))
    .mockResolvedValueOnce(new Response('{"id":12,"existing":true}'))
    .mockResolvedValueOnce(new Response('{"loaded":true,"entries":[]}'))
  vi.stubGlobal('fetch', fetch)
  expect(await openCatalogue.status()).toEqual({ loaded: false, downloadAllowed: false })
  expect(await openCatalogue.status()).toEqual({ loaded: false, downloadAllowed: true })
  await openCatalogue.add('maker_blue')
  expect(fetch.mock.calls[2]).toEqual(['/api/filaments/open-catalogue/add',
    expect.objectContaining({ method: 'POST', body: '{"id":"maker_blue"}' })])
  await openCatalogue.search('blue & green')
  expect(fetch.mock.calls[3][0]).toBe('/api/filaments/open-catalogue/search?q=blue%20%26%20green')
})
