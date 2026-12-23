// Store only route templates. Display links, camera tokens and serials never
// belong in storage. All failures in this tab share one reload per build.
export function reloadOnce(address: string) {
  if (!navigator.onLine) return
  const build = typeof __APP_VERSION__ === 'string' ? __APP_VERSION__ : 'dev'
  const prefix = 'odin.pageReload.' + build + ':'
  try {
    if (Object.keys(sessionStorage).some(key => key.startsWith(prefix))) return
    sessionStorage.setItem(prefix + address, '1')
  } catch {
    // Without a durable marker an automatic reload could loop.
    return
  }
  window.location.reload()
}

export class PageLoadError extends Error {
  constructor(readonly address: string) {
    super(address)
  }
}
