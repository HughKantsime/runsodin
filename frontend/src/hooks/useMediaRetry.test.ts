import { act, cleanup, renderHook } from '@testing-library/react'
import { afterEach, expect, test, vi } from 'vitest'
import { useMediaRetry } from './useMediaRetry'

afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.useRealTimers() })

test('checks once per video, reloads once, then requests the player fallback', async () => {
  const fetch = vi.fn().mockResolvedValue(new Response())
  vi.stubGlobal('fetch', fetch)
  const { result } = renderHook(() => useMediaRetry(8, '"source"'))
  await act(async () => { await Promise.all([result.current.onError(), result.current.onError()]) })
  expect(fetch).toHaveBeenCalledExactlyOnceWith('/api/timelapses/8/stream?version=%22source%22', expect.objectContaining({ method: 'HEAD' }))
  expect(result.current).toMatchObject({ attempt: 1, failed: false })
  await act(() => result.current.onError())
  expect(result.current).toMatchObject({ attempt: 1, failed: true })
  expect(result.current.error).toBeFalsy()
  await act(() => result.current.onError())
  expect(fetch).toHaveBeenCalledTimes(2)
  act(() => result.current.reset())
  expect(result.current).toMatchObject({ attempt: 0, failed: false })
})

test('four busy responses give the busy message without replacing the video', async () => {
  vi.useFakeTimers()
  const fetch = vi.fn().mockResolvedValue(new Response(null, { status: 503, headers: { 'Retry-After': '1' } }))
  vi.stubGlobal('fetch', fetch)
  const { result } = renderHook(() => useMediaRetry(8))
  await act(async () => {
    const pending = result.current.onError()
    await vi.advanceTimersByTimeAsync(3000)
    await pending
  })
  expect(fetch).toHaveBeenCalledTimes(4)
  expect(result.current).toMatchObject({ attempt: 0, failed: true, error: 'This recording is busy right now. Try again in a moment.' })
})

test('the second check can still report an offline archive', async () => {
  const fetch = vi.fn().mockResolvedValueOnce(new Response())
    .mockResolvedValueOnce(new Response(null, { status: 503, headers: { 'X-Archive-Error': 'offline' } }))
  vi.stubGlobal('fetch', fetch)
  const { result } = renderHook(() => useMediaRetry(8))
  await act(() => result.current.onError())
  await act(() => result.current.onError())
  expect(result.current.error).toContain('archive folder is offline')
})

test.each(['unmount', 'reset', 'id change', 'version change'])('%s aborts and ignores a late response', async action => {
  let finish!: (response: Response) => void
  const fetch = vi.fn().mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  vi.stubGlobal('fetch', fetch)
  const { result, rerender, unmount } = renderHook(({ id, tag }) => useMediaRetry(id, tag), { initialProps: { id: 8, tag: '"v1"' } })
  const pending = result.current.onError()
  const signal = fetch.mock.calls[0][1].signal
  expect(signal.aborted).toBe(false)
  if (action === 'unmount') unmount()
  if (action === 'reset') act(() => result.current.reset())
  if (action === 'id change') rerender({ id: 9, tag: '"v1"' })
  if (action === 'version change') rerender({ id: 8, tag: '"v2"' })
  expect(signal.aborted).toBe(true)
  await act(async () => { finish(new Response()); await pending })
  expect(result.current).toMatchObject({ attempt: 0, failed: false })
})
