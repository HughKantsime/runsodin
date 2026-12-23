// Share the cooldown across pages and builds without storing any part of the URL.
const reloadKey = 'odin.pageReload'

function recentlyReloaded() {
  const last = sessionStorage.getItem(reloadKey)
  return last !== null && Date.now() - Number(last) < 60_000
}

export async function reloadOnce(controller = new AbortController()) {
  const timeout = window.setTimeout(() => controller.abort(), 5000)
  try {
    if (recentlyReloaded()) return
    const { signal } = controller
    // The SPA route only supports GET. Its explicit filename also bypasses
    // the service worker's offline fallback for /.
    const response = await fetch('/index.html', { cache: 'no-store', redirect: 'error', signal })
    // Another failure may have recovered while this request was in flight.
    if (!response.ok || signal.aborted || recentlyReloaded()) return
    sessionStorage.setItem(reloadKey, String(Date.now()))
  } catch {
    // Leave manual reload available if the server or storage is unavailable.
    return
  } finally {
    window.clearTimeout(timeout)
  }
  window.location.reload()
}

export class PageLoadError extends Error {
  constructor(readonly address: string) {
    super(address)
  }
}
