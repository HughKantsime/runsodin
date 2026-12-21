export type DisplaySession = { id: number; cameras: boolean }
export type DisplayRead = '/auth/me' | '/printers?active_only=true' | '/alerts/summary'
export type DisplayRequest = (path: DisplayRead | '/auth/ws-token') => Promise<Response>
export type DisplayClient = DisplaySession & { request: DisplayRequest }

// The long-lived link is confined to the exchange body. The non-secret id
// prevents a second tab's cookie from silently switching this TV to another link.
export function displayExchange(link: string, update: (client: DisplayClient | null | undefined) => void) {
  let session: DisplaySession | undefined
  let pending: Promise<boolean> | undefined
  let timer: number | undefined
  let deadline: number | undefined
  let active = false
  let invalid = false

  function stop() {
    active = false
    window.clearTimeout(deadline)
    window.clearTimeout(timer)
  }

  function refuse() {
    invalid = true
    window.clearTimeout(deadline)
    window.clearTimeout(timer)
    if (active) update(null)
    return false
  }

  async function exchange() {
    const controller = new AbortController()
    const timeout = window.setTimeout(() => controller.abort(), 15_000)
    try {
      if (!link) return refuse()
      const response = await fetch('/api/display/session', {
        signal: controller.signal, method: 'POST', credentials: 'same-origin', redirect: 'error',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ token: link }),
      })
      if (response.status === 401 || response.status === 403) return refuse()
      if (!response.ok) throw new Error()
      const next: DisplaySession = await response.json()
      if (!Number.isInteger(next.id) || typeof next.cameras !== 'boolean') return refuse()
      session = next
      if (active && !invalid) {
        window.clearTimeout(deadline)
        // Stop showing cached data if the host goes offline during renewal.
        // Leave the retry running so a valid screen recovers on its own.
        deadline = window.setTimeout(() => update(undefined), 15 * 60_000)
        update({ ...next, request })
        timer = window.setTimeout(renew, 13 * 60_000)
      }
      return true
    } catch {
      if (active && !invalid) timer = window.setTimeout(renew, 30_000)
      return false
    } finally {
      window.clearTimeout(timeout)
    }
  }

  function renew() {
    if (invalid || !active) return Promise.resolve(false)
    window.clearTimeout(timer)
    return pending ??= exchange().finally(() => { pending = undefined })
  }

  function read(path: DisplayRead, headers: HeadersInit) {
    return fetch('/api/v1' + path, { credentials: 'same-origin', redirect: 'error', headers })
  }

  async function request(path: DisplayRead | '/auth/ws-token') {
    const send = () => {
      const headers = { 'X-ODIN-Display': String(session?.id) }
      return path === '/auth/ws-token'
        ? fetch('/api/v1/auth/ws-token', { method: 'POST', credentials: 'same-origin', redirect: 'error', headers })
        : read(path, headers)
    }
    if (!active || invalid) throw new Error()
    const response = await send()
    if (response.status !== 401 || !await renew()) return response
    const retry = await send()
    if (retry.status === 401) refuse()
    return retry
  }

  return () => {
    active = true
    void renew()
    return stop
  }
}
