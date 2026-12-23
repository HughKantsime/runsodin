// Share one attempt across pages and builds until a lazy page is shown.
const reloadKey = 'odin.pageReload'

export function clearPageReload() {
  try {
    sessionStorage.removeItem(reloadKey)
  } catch {
    // Blocked storage must not prevent a loaded page from rendering.
  }
}

export async function reloadOnce(stillMounted = () => true) {
  const controller = new AbortController()
  const timeout = window.setTimeout(() => controller.abort(), 5000)
  try {
    if (sessionStorage.getItem(reloadKey) !== null) return
    const { signal } = controller
    const response = await fetch(location.href, { cache: 'no-store', redirect: 'error', signal })
    // Another failure may have recovered while this request was in flight.
    if (!response.ok || signal.aborted || !stillMounted() || sessionStorage.getItem(reloadKey) !== null) return
    sessionStorage.setItem(reloadKey, '1')
  } catch {
    // Leave manual reload available if the server or storage is unavailable.
    return
  } finally {
    window.clearTimeout(timeout)
  }
  window.location.reload()
}

export class PageLoadError extends Error {}
