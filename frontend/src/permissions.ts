/**
 * In-memory RBAC state.
 *
 * Identity and authorization documents are deliberately never persisted in
 * browser storage: school lab machines are frequently shared between users.
 * ProtectedRoute reloads this state from the HttpOnly session after every
 * document bootstrap. Until that succeeds, authorization fails closed.
 */

interface CachedUser {
  has_local_password?: boolean
  id?: number
  group_id?: number | null
  username: string
  role: string
}

interface PermissionsConfig {
  page_access?: Record<string, string[]>
  action_access?: Record<string, string[]>
}

const LEGACY_SENSITIVE_KEYS = [
  'odin_user',
  'rbac_permissions',
  'odin_token',
  'access_token',
  'refresh_token',
  'mfa_token',
  'reset_token',
]

export const PRINCIPAL_CHANGED = 'odin:principal-changed'
type RefreshResult = PermissionsConfig | null
let finishRefresh: ((result: RefreshResult | Promise<RefreshResult>) => void) | null = null
let currentUser: CachedUser | null = null
let permissions: PermissionsConfig | null = null

export function purgeLegacySensitiveStorage(): void {
  if (typeof window === 'undefined') return
  for (const name of ['localStorage', 'sessionStorage'] as const) {
    try {
      const storage = window[name]
      for (const key of LEGACY_SENSITIVE_KEYS) storage.removeItem(key)
    } catch { /* Blocked storage must not prevent in-memory sign-out. */ }
  }
}

export async function clearSensitiveBrowserState(): Promise<void> {
  const finish = finishRefresh
  finishRefresh = null
  currentUser = null
  permissions = null
  purgeLegacySensitiveStorage()

  try {
    await purgeBrowserStores()
  } finally {
    // Both the refresh result and the principal event can redirect ProtectedRoute.
    finish?.(null)
    if (typeof window !== 'undefined') window.dispatchEvent(new Event(PRINCIPAL_CHANGED))
  }
}

async function purgeBrowserStores(): Promise<void> {
  if (typeof window === 'undefined') return
  if ('caches' in window) {
    const names = await window.caches.keys()
    await Promise.all(names.map((name) => window.caches.delete(name)))
  }
  const indexedDBWithList = window.indexedDB as IDBFactory & {
    databases?: () => Promise<Array<{ name?: string }>>
  }
  if (indexedDBWithList?.databases) {
    const databases = await indexedDBWithList.databases()
    await Promise.all(databases.map(database => new Promise<void>((resolve) => {
      if (!database.name) return resolve()
      const request = indexedDBWithList.deleteDatabase(database.name)
      request.onsuccess = () => resolve()
      request.onerror = () => resolve()
      request.onblocked = () => resolve()
    })))
  }
}

export function getCurrentUser(): CachedUser | null {
  return currentUser
}

export function canAccessPage(page: string): boolean {
  if (!currentUser || !permissions?.page_access) return false
  return permissions.page_access[page]?.includes(currentUser.role) ?? false
}

export function canDo(action: string): boolean {
  if (!currentUser || !permissions?.action_access) return false
  return permissions.action_access[action]?.includes(currentUser.role) ?? false
}

export function refreshPermissions(meResponse?: Response): Promise<RefreshResult> {
  // Forward earlier callers to the newest request. Sign-out settles the entire chain.
  const previous = finishRefresh
  const result = new Promise<RefreshResult>(resolve => { finishRefresh = resolve })
  previous?.(result)
  void loadPermissions(finishRefresh, meResponse)
  return result
}

async function loadPermissions(finish: typeof finishRefresh, meResponse?: Response) {
  purgeLegacySensitiveStorage()
  try {
    const headers: Record<string, string> = { 'Content-Type': 'application/json' }
    const [meRes, permRes] = await Promise.all([
      meResponse ?? fetch('/api/auth/me', { headers, credentials: 'include' }),
      fetch('/api/permissions', { headers, credentials: 'include' }),
    ])
    if (!meRes.ok || !permRes.ok) throw new Error('Not authenticated')
    const me = await meRes.json()
    const data = await permRes.json()
    if (!data) throw new Error('Permissions unavailable')
    if (finish !== finishRefresh) return
    currentUser = { id: me.id, group_id: me.group_id ?? null, username: me.username, role: me.role,
      has_local_password: me.has_local_password }
    permissions = data
    finish(data)
    finishRefresh = null
    if (typeof window !== 'undefined') window.dispatchEvent(new Event(PRINCIPAL_CHANGED))
  } catch {
    if (finish !== finishRefresh) return
    await clearSensitiveBrowserState()
  }
}

// Remove sensitive values written by releases before the in-memory model.
purgeLegacySensitiveStorage()
