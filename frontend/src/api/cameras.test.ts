import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest'
import { timelapses } from './cameras'
afterEach(() => vi.unstubAllGlobals())
test('detail reads actual ETag and DELETE carries exact header and credentials', async () => {
  const fetch = vi.fn().mockResolvedValueOnce(new Response(JSON.stringify({ id: 17, print_name: 'Mounting bracket' }), { headers: { ETag: '"actual-nonce"' } })).mockResolvedValueOnce(new Response(null, { status: 204 })); vi.stubGlobal('fetch', fetch)
  const detail = await timelapses.detail(17); await timelapses.delete(17, detail.etag)
  expect(detail.row.print_name).toBe('Mounting bracket')
  expect(fetch.mock.calls[1]).toEqual(['/api/timelapses/17', { method: 'DELETE', credentials: 'include', headers: { 'If-Match': '"actual-nonce"' }, signal: undefined }])
})
test('missing or malformed ETag never fabricates a deletion precondition', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({ id: 17 }))))
  await expect(timelapses.detail(17)).rejects.toThrow(/no verified lifetime/)
  await expect(timelapses.delete(17, '17')).rejects.toThrow(/Exact lifetime/); expect(fetch).toHaveBeenCalledTimes(1)
})
test('412 is preserved for explicit UI refresh, and non204 never claims completed retirement', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(new Response(JSON.stringify({ detail: 'changed' }), { status: 412 })).mockResolvedValueOnce(new Response('{}')))
  await expect(timelapses.delete(17, '"original"')).rejects.toMatchObject({ status: 412 })
  await expect(timelapses.delete(17, '"original"')).rejects.toThrow(/not confirmed/)
})

test.each([{ all_ready: true } as const, { timelapse_ids: [17, 19] }])('re-check posts selection with session cookies and no raw credential: %j', async selection => {
  const page = { results: [{ timelapse_id: 17, status: 're-admitted', changed: true }], next_after_id: 100 }
  const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify(page))); vi.stubGlobal('fetch', fetch)
  const controller = new AbortController()
  expect(await timelapses.recheckFacts(selection, 100, controller.signal)).toEqual(page)
  expect(fetch).toHaveBeenCalledExactlyOnceWith('/api/timelapses/recheck-facts?after_id=100', {
    method: 'POST', credentials: 'include', signal: controller.signal,
    headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(selection),
  })
})

test('re-check propagates refusal without retry', async () => {
  const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: 'Superadmin access required' }), { status: 403 })); vi.stubGlobal('fetch', fetch)
  await expect(timelapses.recheckFacts({ all_ready: true })).rejects.toMatchObject({ status: 403, message: 'Superadmin access required' })
  expect(fetch).toHaveBeenCalledTimes(1)
})

test('release requires an exact recording version and returns the untouched files', async () => {
  const leftovers = [{ relative_path: 'video.mp4', byte_count: 123, reason: 'object_changed' }]
  const fetch = vi.fn().mockResolvedValueOnce(new Response(JSON.stringify({ leftovers })))
    .mockResolvedValueOnce(new Response(null, { status: 204 }))
  vi.stubGlobal('fetch', fetch)
  await expect(timelapses.release(17, 'invalid')).rejects.toThrow(/Refresh/)
  expect(await timelapses.release(17, '"version"')).toEqual(leftovers)
  expect(fetch.mock.calls[0]).toEqual(['/api/timelapses/17?release=true', { method: 'DELETE', credentials: 'include', headers: { 'If-Match': '"version"' }, signal: undefined }])
  expect(await timelapses.release(17, '"version"')).toEqual([])
})

test('distinguishes slow verification from an offline archive', async () => {
  const fetch = vi.fn().mockResolvedValue(new Response(null, { status: 503, headers: { 'X-Archive-Error': 'slow' } }))
  vi.stubGlobal('fetch', fetch)
  await expect(timelapses.checkMedia(17)).rejects.toThrow(/taking too long/)
  expect(fetch).toHaveBeenCalledWith('/api/timelapses/17/download', expect.objectContaining({ method: 'HEAD' }))
})

describe('recording availability', () => {
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers() })

  function busy(retryAfter = '1') {
    return new Response(null, { status: 503, headers: { 'Retry-After': retryAfter } })
  }

  test('checks the versioned stream when requested and defaults to download', async () => {
    const fetch = vi.fn().mockResolvedValue(new Response())
    vi.stubGlobal('fetch', fetch)
    const { signal } = new AbortController()
    const options = { method: 'HEAD', credentials: 'include', signal }
    await timelapses.checkMedia(17, signal, '"exact"', 'stream')
    await timelapses.checkMedia(17, signal, '"exact"')
    expect(fetch.mock.calls).toEqual([
      ['/api/timelapses/17/stream?version=%22exact%22', options],
      ['/api/timelapses/17/download?version=%22exact%22', options],
    ])
  })

  test('waits a full second before each repeat and preserves the recording version', async () => {
    const fetch = vi.fn().mockResolvedValueOnce(busy()).mockResolvedValueOnce(busy()).mockResolvedValueOnce(new Response())
    vi.stubGlobal('fetch', fetch)
    const { signal } = new AbortController()
    const check = timelapses.checkMedia(17, signal, '"exact"')
    for (let count = 1; count <= 2; count++) {
      await vi.advanceTimersByTimeAsync(999)
      expect(fetch).toHaveBeenCalledTimes(count)
      await vi.advanceTimersByTimeAsync(1)
      expect(fetch).toHaveBeenCalledTimes(count + 1)
    }
    await expect(check).resolves.toBeUndefined()
    for (const call of fetch.mock.calls) {
      expect(call).toEqual(['/api/timelapses/17/download?version=%22exact%22', { method: 'HEAD', credentials: 'include', signal }])
    }
  })

  test('reports a busy recording after four requests', async () => {
    const fetch = vi.fn().mockResolvedValue(busy())
    vi.stubGlobal('fetch', fetch)
    const check = expect(timelapses.checkMedia(17)).rejects.toThrow('This recording is busy right now. Try again in a moment.')
    await vi.advanceTimersByTimeAsync(3000)
    await check
    expect(fetch).toHaveBeenCalledTimes(4)
  })

  test.each(['20', '30'])('caps Retry-After %s at two seconds', async seconds => {
    const fetch = vi.fn().mockResolvedValueOnce(busy(seconds)).mockResolvedValueOnce(new Response())
    vi.stubGlobal('fetch', fetch)
    const check = timelapses.checkMedia(17)
    await vi.advanceTimersByTimeAsync(1999)
    expect(fetch).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(1)
    await expect(check).resolves.toBeUndefined()
    expect(fetch).toHaveBeenCalledTimes(2)
  })

  test.each([null, '0', '-1', '1.5', 'abc', '31', '1e1'])('does not retry a 503 with Retry-After %s', async value => {
    const fetch = vi.fn().mockResolvedValue(value === null ? new Response(null, { status: 503 }) : busy(value))
    vi.stubGlobal('fetch', fetch)
    await expect(timelapses.checkMedia(17)).rejects.toThrow('Media unavailable (503).')
    expect(fetch).toHaveBeenCalledTimes(1)
  })

  test('does not retry another status with Retry-After', async () => {
    const fetch = vi.fn().mockResolvedValue(new Response(null, { status: 429, headers: { 'Retry-After': '1' } }))
    vi.stubGlobal('fetch', fetch)
    await expect(timelapses.checkMedia(17)).rejects.toMatchObject({ code: 'status', message: expect.stringContaining('Media unavailable (429).') })
    expect(fetch).toHaveBeenCalledTimes(1)
  })

  test('aborting during the wait cancels the timer and the next request', async () => {
    const fetch = vi.fn().mockResolvedValue(busy())
    vi.stubGlobal('fetch', fetch)
    const controller = new AbortController()
    const check = timelapses.checkMedia(17, controller.signal)
    await vi.advanceTimersByTimeAsync(500)
    controller.abort()
    await expect(check).rejects.toMatchObject({ name: 'AbortError' })
    expect(vi.getTimerCount()).toBe(0)
    await vi.advanceTimersByTimeAsync(3000)
    expect(fetch).toHaveBeenCalledTimes(1)
  })

  test('an offline archive takes precedence over Retry-After', async () => {
    const response = busy()
    response.headers.set('X-Archive-Error', 'offline')
    const fetch = vi.fn().mockResolvedValue(response)
    vi.stubGlobal('fetch', fetch)
    await expect(timelapses.checkMedia(17)).rejects.toThrow('the archive folder is offline')
    expect(fetch).toHaveBeenCalledTimes(1)
  })
})
