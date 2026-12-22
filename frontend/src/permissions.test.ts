import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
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


describe('in-memory permission state', () => {
  afterEach(() => { vi.unstubAllGlobals() })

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

  it('announces sign-out once after the last IndexedDB deletion succeeds', async ({ onTestFinished }) => {
    const request = { onsuccess: null as (() => void) | null }
    vi.stubGlobal('indexedDB', {
      databases: async () => [{ name: 'private' }],
      deleteDatabase: () => request,
    })
    const changed = vi.fn()
    window.addEventListener(PRINCIPAL_CHANGED, changed)
    onTestFinished(() => window.removeEventListener(PRINCIPAL_CHANGED, changed))

    const clearing = clearSensitiveBrowserState()
    await vi.waitFor(() => expect(request.onsuccess).toBeTypeOf('function'))
    expect(changed).not.toHaveBeenCalled()
    request.onsuccess!()
    await clearing
    expect(changed).toHaveBeenCalledOnce()
  })

  it('announces sign-out once even when the purge rejects', async ({ onTestFinished }) => {
    const error = new Error('Cache Storage unavailable')
    vi.stubGlobal('caches', { keys: vi.fn().mockRejectedValue(error) })
    const changed = vi.fn()
    window.addEventListener(PRINCIPAL_CHANGED, changed)
    onTestFinished(() => window.removeEventListener(PRINCIPAL_CHANGED, changed))

    await expect(clearSensitiveBrowserState()).rejects.toBe(error)
    expect(changed).toHaveBeenCalledOnce()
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
