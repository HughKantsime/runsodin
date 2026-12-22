import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import {
  canAccessPage,
  canDo,
  clearSensitiveBrowserState,
  getCurrentUser,
  PRINCIPAL_CHANGED,
  purgeLegacySensitiveStorage,
  refreshPermissions,
} from './permissions'


function response(body: unknown, ok = true): Response {
  return { ok, json: async () => body } as Response
}

function watchPrincipal() {
  const changed = vi.fn(() => getCurrentUser())
  window.addEventListener(PRINCIPAL_CHANGED, changed)
  onTestFinished(() => window.removeEventListener(PRINCIPAL_CHANGED, changed))
  return changed
}

function slowDeletion() {
  const request = { onsuccess: null as (() => void) | null }
  const databases = vi.fn().mockResolvedValueOnce([{ name: 'private' }]).mockResolvedValue([])
  vi.stubGlobal('indexedDB', { databases, deleteDatabase: () => request })
  return { request, databases }
}


describe('in-memory permission state', () => {
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  beforeEach(async () => {
    window.localStorage.clear()
    window.sessionStorage.clear()
    vi.restoreAllMocks()
    await clearSensitiveBrowserState()
  })

  it('purges legacy identity, permission, and token storage at bootstrap', () => {
    for (const key of ['odin_user', 'rbac_permissions', 'odin_token', 'access_token', 'mfa_token']) {
      window.localStorage.setItem(key, 'sensitive')
      window.sessionStorage.setItem(key, 'sensitive')
    }
    window.localStorage.setItem('odin-theme', 'dark')

    purgeLegacySensitiveStorage()

    expect(window.localStorage.getItem('odin-theme')).toBe('dark')
    expect(window.localStorage.getItem('odin_user')).toBeNull()
    expect(window.localStorage.getItem('rbac_permissions')).toBeNull()
    expect(window.sessionStorage.getItem('access_token')).toBeNull()
  })

  it('fails closed until server identity and permissions load into memory', async () => {
    expect(getCurrentUser()).toBeNull()
    expect(canAccessPage('settings')).toBe(false)
    expect(canDo('jobs.approve')).toBe(false)

    vi.stubGlobal('fetch', vi.fn()
      .mockResolvedValueOnce(response({ id: 3, group_id: 1, username: 'admin@school.test', role: 'admin' }))
      .mockResolvedValueOnce(response({
        page_access: { settings: ['admin'] },
        action_access: { 'jobs.approve': ['admin', 'operator'] },
      })))

    expect(await refreshPermissions()).not.toBeNull()
    expect(getCurrentUser()).toEqual({ id: 3, group_id: 1, username: 'admin@school.test', role: 'admin' })
    expect(canAccessPage('settings')).toBe(true)
    expect(canDo('jobs.approve')).toBe(true)
    expect(window.localStorage.getItem('odin_user')).toBeNull()
    expect(window.localStorage.getItem('rbac_permissions')).toBeNull()
  })

  it('clears in-memory authorization and preserves non-sensitive preferences', async () => {
    vi.stubGlobal('fetch', vi.fn()
      .mockResolvedValueOnce(response({ username: 'student@school.test', role: 'viewer' }))
      .mockResolvedValueOnce(response({ page_access: { jobs: ['viewer'] }, action_access: {} })))
    await refreshPermissions()
    window.localStorage.setItem('odin-theme', 'light')
    window.localStorage.setItem('odin_user', 'legacy')

    await clearSensitiveBrowserState()

    expect(getCurrentUser()).toBeNull()
    expect(canAccessPage('jobs')).toBe(false)
    expect(window.localStorage.getItem('odin_user')).toBeNull()
    expect(window.localStorage.getItem('odin-theme')).toBe('light')
  })

  it('announces sign-out once after the last IndexedDB deletion succeeds', async () => {
    const { request } = slowDeletion()
    const changed = watchPrincipal()

    const clearing = clearSensitiveBrowserState()
    await vi.waitFor(() => expect(request.onsuccess).toBeTypeOf('function'))
    expect(changed).not.toHaveBeenCalled()
    request.onsuccess!()
    await clearing
    expect(changed).toHaveBeenCalledOnce()
  })

  it('deletes every database and announces once before rethrowing a cache listing error', async () => {
    const error = new Error('Cache Storage unavailable')
    vi.stubGlobal('caches', { keys: vi.fn().mockRejectedValue(error) })
    const deleteDatabase = vi.fn(() => {
      const request = { onsuccess: null as (() => void) | null }
      queueMicrotask(() => request.onsuccess!())
      return request
    })
    vi.stubGlobal('indexedDB', { databases: async () => [{ name: 'a' }, { name: 'b' }], deleteDatabase })
    const changed = watchPrincipal()

    await expect(clearSensitiveBrowserState()).rejects.toBe(error)
    expect(deleteDatabase.mock.calls).toEqual([['a'], ['b']])
    expect(changed).toHaveBeenCalledOnce()
  })

  it('waits for slow cache deletions and reports the first error even if IndexedDB also fails', async () => {
    vi.useFakeTimers()
    const error = new Error('Cannot delete cache')
    let finish!: () => void
    const slow = new Promise<void>(resolve => { finish = resolve })
    vi.stubGlobal('caches', {
      keys: async () => ['failed', 'slow'],
      delete: vi.fn().mockRejectedValueOnce(error).mockReturnValueOnce(slow),
    })
    const databases = vi.fn().mockRejectedValue(new Error('Cannot list databases'))
    vi.stubGlobal('indexedDB', { databases })
    const changed = watchPrincipal()
    const settled = vi.fn()
    const clearing = clearSensitiveBrowserState().finally(settled)
    const rejected = expect(clearing).rejects.toBe(error)
    await vi.advanceTimersByTimeAsync(0)
    expect(settled).not.toHaveBeenCalled()
    expect(changed).not.toHaveBeenCalled()
    finish()
    await rejected
    expect(databases).toHaveBeenCalledOnce()
    expect(changed).toHaveBeenCalledOnce()
  })

  it('queues a failing clear behind an earlier IndexedDB deletion', async () => {
    vi.useFakeTimers()
    const { request, databases } = slowDeletion()
    const error = new Error('Cannot list caches')
    const keys = vi.fn().mockResolvedValueOnce([]).mockRejectedValueOnce(error)
    vi.stubGlobal('caches', { keys })
    const changed = watchPrincipal()
    const first = clearSensitiveBrowserState()
    const second = expect(clearSensitiveBrowserState()).rejects.toBe(error)
    await vi.advanceTimersByTimeAsync(0)
    expect(keys).toHaveBeenCalledOnce()
    expect(changed).not.toHaveBeenCalled()
    request.onsuccess!()
    await Promise.all([first, second])
    expect(databases).toHaveBeenCalledTimes(2)
    expect(changed).toHaveBeenCalledTimes(2)
  })

  it('announces and releases the refresh at five seconds if a deletion never settles', async () => {
    vi.useFakeTimers()
    vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(response({}))
      .mockReturnValueOnce(new Promise<Response>(() => {})))
    await refreshPermissions(response({ username: 'member', role: 'viewer' }))
    expect(getCurrentUser()).not.toBeNull()
    slowDeletion()
    const changed = watchPrincipal()
    const settled = vi.fn()
    const refresh = refreshPermissions(response({}))
    refresh.then(settled)
    const clearing = clearSensitiveBrowserState()
    expect(getCurrentUser()).toBeNull()
    await vi.advanceTimersByTimeAsync(4999)
    expect(getCurrentUser()).toBeNull()
    expect(changed).not.toHaveBeenCalled()
    expect(settled).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1)
    expect(settled).toHaveBeenCalledExactlyOnceWith(null)
    expect(changed).toHaveBeenCalledOnce()
    expect(getCurrentUser()).toBeNull()
    await clearing
  })

  it('still deletes every database when the cache listing never answers', async () => {
    vi.useFakeTimers()
    vi.stubGlobal('caches', { keys: () => new Promise(() => {}), delete: vi.fn() })
    const deleteDatabase = vi.fn(() => {
      const request = { onsuccess: null as (() => void) | null }
      queueMicrotask(() => request.onsuccess?.())
      return request
    })
    vi.stubGlobal('indexedDB', { databases: vi.fn().mockResolvedValue([{ name: 'private' }, { name: 'other' }]), deleteDatabase })
    const changed = watchPrincipal()
    const clearing = clearSensitiveBrowserState()
    await vi.advanceTimersByTimeAsync(4999)
    expect(deleteDatabase.mock.calls).toEqual([['private'], ['other']])
    expect(changed).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1)
    expect(changed).toHaveBeenCalledOnce()
    await clearing
  })

  it('ignores a successful in-flight refresh until sign-out settles it with null', async () => {
    vi.useFakeTimers()
    const { request } = slowDeletion()
    const changed = watchPrincipal()
    let finish!: (value: Response) => void
    vi.stubGlobal('fetch', vi.fn()
      .mockResolvedValueOnce(response({ username: 'member', role: 'viewer' }))
      .mockReturnValueOnce(new Promise<Response>(resolve => { finish = resolve })))
    const settled = vi.fn()
    const refresh = refreshPermissions()
    refresh.then(settled)
    const clearing = clearSensitiveBrowserState()
    await vi.advanceTimersByTimeAsync(0)
    finish(response({ page_access: { jobs: ['viewer'] } }))
    await vi.advanceTimersByTimeAsync(0)
    expect(getCurrentUser()).toBeNull()
    expect(settled).not.toHaveBeenCalled()
    expect(changed).not.toHaveBeenCalled()
    request.onsuccess!()
    await clearing
    expect(await refresh).toBeNull()
    expect(getCurrentUser()).toBeNull()
    expect(changed).toHaveBeenCalledOnce()
  })

  it('queues exactly one further clear for a 401 refresh started during sign-out', async () => {
    vi.useFakeTimers()
    const { request, databases } = slowDeletion()
    const changed = watchPrincipal()
    const clearing = clearSensitiveBrowserState()
    await vi.advanceTimersByTimeAsync(0)
    vi.stubGlobal('fetch', vi.fn()
      .mockResolvedValueOnce(new Response(null, { status: 401 }))
      .mockResolvedValueOnce(response({})))
    const settled = vi.fn()
    const refresh = refreshPermissions()
    refresh.then(settled)
    await vi.advanceTimersByTimeAsync(0)
    expect(settled).not.toHaveBeenCalled()
    expect(changed).not.toHaveBeenCalled()
    request.onsuccess!()
    await clearing
    expect(await refresh).toBeNull()
    expect(databases).toHaveBeenCalledTimes(2)
    expect(changed).toHaveBeenCalledTimes(2)
    expect(getCurrentUser()).toBeNull()
  })

  it('keeps a valid session refreshed during sign-out when the late event fires', async () => {
    vi.useFakeTimers()
    const { request } = slowDeletion()
    const changed = watchPrincipal()
    const clearing = clearSensitiveBrowserState()
    await vi.advanceTimersByTimeAsync(0)
    const user = { username: 'member', role: 'viewer' }
    vi.stubGlobal('fetch', vi.fn()
      .mockResolvedValueOnce(response(user))
      .mockResolvedValueOnce(response({ page_access: { jobs: ['viewer'] } })))
    await refreshPermissions()
    expect(getCurrentUser()).toMatchObject(user)
    expect(changed).toHaveBeenCalledOnce()
    request.onsuccess!()
    await clearing
    expect(changed).toHaveBeenCalledTimes(2)
    expect(changed).toHaveLastReturnedWith(expect.objectContaining(user))
    expect(getCurrentUser()).toMatchObject(user)
    expect(canAccessPage('jobs')).toBe(true)
  })

  it('keeps the protected route refresh pending until an expired session is purged', async () => {
    let finish!: (names: string[]) => void
    const keys = vi.fn(() => new Promise<string[]>(resolve => { finish = resolve }))
    vi.stubGlobal('caches', { keys })
    vi.stubGlobal('fetch', vi.fn()
      .mockResolvedValueOnce(new Response(null, { status: 401 }))
      .mockResolvedValueOnce(response({})))
    const settled = vi.fn()
    const refresh = refreshPermissions()
    refresh.then(settled)
    await vi.waitFor(() => expect(keys).toHaveBeenCalledOnce())
    expect(settled).not.toHaveBeenCalled()
    finish([])
    expect(await refresh).toBeNull()
  })

  it('uses the session identity already checked by the setup wizard when loading action permissions', async () => {
    const request = vi.fn().mockResolvedValue(response({ action_access: { 'printers.add': ['admin'] } }))
    vi.stubGlobal('fetch', request)
    await refreshPermissions(response({ username: 'setup-admin', role: 'admin' }))
    expect(request).toHaveBeenCalledExactlyOnceWith('/api/permissions', expect.objectContaining({ credentials: 'include' }))
    expect(getCurrentUser()?.role).toBe('admin')
    expect(canDo('printers.add')).toBe(true)
  })

  it.each(['older first', 'newer first', 'older failed'])('returns the newest permissions to both callers (%s)', async order => {
    const latest = { page_access: { jobs: ['operator'] } }
    let finishFirst!: (value: Response) => void
    let finishSecond!: (value: Response) => void
    vi.stubGlobal('fetch', vi.fn()
      .mockReturnValueOnce(new Promise<Response>(resolve => { finishFirst = resolve }))
      .mockReturnValueOnce(new Promise<Response>(resolve => { finishSecond = resolve })))
    const first = refreshPermissions(response({ username: 'member', role: 'viewer' }))
    const second = refreshPermissions(response({ username: 'member', role: 'operator' }))
    if (order === 'newer first') {
      finishSecond(response(latest))
      await second
      finishFirst(response({}))
    } else {
      finishFirst(response({}, order !== 'older failed'))
      finishSecond(response(latest))
    }
    expect(await Promise.all([first, second])).toEqual([latest, latest])
    expect(getCurrentUser()?.role).toBe('operator')
    expect(canAccessPage('jobs')).toBe(true)
  })

  it('returns null to all overlapping callers when sign-out wins', async () => {
    let finish!: (value: Response) => void
    const delayed = new Promise<Response>(resolve => { finish = resolve })
    vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(response({})).mockReturnValueOnce(delayed))
    const user = { username: 'member', role: 'operator' }
    const first = refreshPermissions(response(user))
    const second = refreshPermissions(response(user))
    await clearSensitiveBrowserState()
    finish(response({ page_access: { jobs: ['operator'] } }))
    expect(await Promise.all([first, second])).toEqual([null, null])
    expect(getCurrentUser()).toBeNull()
    expect(canAccessPage('jobs')).toBe(false)
  })
})
