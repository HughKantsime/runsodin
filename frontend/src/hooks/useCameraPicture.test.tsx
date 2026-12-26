import { act, cleanup, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import useCameraPicture from './useCameraPicture'

const stream = vi.hoisted(() => ({ status: 'connecting', fallback: false, videoRef: { current: null } }))
vi.mock('./useWebRTC', () => ({ default: () => stream }))
const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
const request = vi.fn()
beforeEach(() => {
  vi.useFakeTimers()
  stream.status = 'connecting'
  request.mockReset().mockResolvedValue({ ok: true, json: async () => ({ state: 'no_picture' }) })
  vi.stubGlobal('fetch', request)
})
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.useRealTimers() })

test('health starts at eight seconds, repeats every ten, and stops on recovery and unmount', async () => {
  const { result, rerender, unmount } = renderHook(() => useCameraPicture(9))
  await advance(7999)
  expect(request).not.toHaveBeenCalled()
  await advance(1)
  expect(request).toHaveBeenCalledWith('/api/cameras/9/health', expect.objectContaining({ credentials: 'include' }))
  expect(result.current.health).toBe('no_picture')
  await advance(9999)
  expect(request).toHaveBeenCalledTimes(1)
  await advance(1)
  expect(request).toHaveBeenCalledTimes(2)
  stream.status = 'live'
  rerender()
  await advance(30000)
  expect(request).toHaveBeenCalledTimes(2)
  expect(result.current.health).toBe('unknown')
  stream.status = 'error'
  rerender()
  await advance(0)
  expect(request).toHaveBeenCalledTimes(3)
  unmount()
  await advance(20000)
  expect(request).toHaveBeenCalledTimes(3)
})

test('a hidden tab pauses health, and a camera change aborts pending work', async () => {
  let hidden = true
  vi.spyOn(document, 'hidden', 'get').mockImplementation(() => hidden)
  const { result, rerender } = renderHook(id => useCameraPicture(id), { initialProps: 9 })
  await advance(20000)
  expect(request).not.toHaveBeenCalled()
  hidden = false
  act(() => document.dispatchEvent(new Event('visibilitychange')))
  await advance(0)
  expect(result.current.health).toBe('no_picture')
  request.mockReturnValueOnce(new Promise(() => {}))
  await advance(10000)
  const signal = request.mock.calls[1][1].signal
  rerender(10)
  expect(signal.aborted).toBe(true)
  expect(result.current.health).toBe('unknown')
  await advance(8000)
  expect(request.mock.lastCall?.[0]).toBe('/api/cameras/10/health')
  hidden = true
  act(() => document.dispatchEvent(new Event('visibilitychange')))
  await advance(30000)
  expect(request).toHaveBeenCalledTimes(3)
})

test('failure starts health immediately, retries keep the cadence and bad responses clear the hint', async () => {
  stream.status = 'error'
  const { result, rerender } = renderHook(() => useCameraPicture(9))
  await advance(0)
  expect(result.current.health).toBe('no_picture')
  stream.status = 'connecting'
  rerender()
  await advance(2000)
  stream.status = 'error'
  rerender()
  expect(request).toHaveBeenCalledTimes(1)
  request.mockResolvedValueOnce({ ok: false, json: async () => ({ state: 'no_picture' }) })
  await advance(8000)
  expect(result.current.health).toBe('unknown')
  await advance(10000)
  expect(result.current.health).toBe('no_picture')
  request.mockRejectedValueOnce(new Error())
  await advance(10000)
  expect(result.current.health).toBe('unknown')
})
