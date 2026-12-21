import ReactDOM from 'react-dom/client'
import { act } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => vi.fn())
vi.mock('./api', () => ({ fetchAPI: api }))
vi.mock('./BrandingContext', () => ({ BrandingProvider: ({ children }) => children }))
vi.mock('./LicenseContext', () => ({ LicenseProvider: ({ children }) => children, useLicense: () => ({ hasFeature: () => false }) }))
vi.mock('./contexts/OrgContext', () => ({ OrgProvider: ({ children }) => children }))
vi.mock('./components/auth/OIDCBootstrap', () => ({ default: ({ children }) => children }))

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (error: Error) => void
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no })
  return { promise, resolve, reject }
}

function catalogue(title: string) {
  const started = deferred<void>()
  const request = deferred<{ default: Record<string, string> }>()
  return {
    load: vi.fn(() => { started.resolve(); return request.promise }),
    started: started.promise,
    finish: () => request.resolve({ default: { 'nav.dashboard': title } }),
    fail: () => request.reject(new Error('Offline')),
  }
}

const rendered = new Set<string>()
let de: ReturnType<typeof catalogue>
let ja: ReturnType<typeof catalogue>
let pick: (locale: string) => Promise<void>
let unmount: () => void
const saved = () => localStorage.getItem('odin-locale')
const puts = () => api.mock.calls.filter(([, options]) => options?.method === 'PUT')
const screen = () => document.getElementById('root')!.textContent

beforeEach(async () => {
  rendered.clear()
  vi.resetModules()
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  localStorage.clear()
  document.body.innerHTML = '<div id="root"></div>'
  const roots = vi.spyOn(ReactDOM, 'createRoot')
  unmount = () => act(() => { roots.mock.results[0]?.value.unmount() })
  api.mockReset().mockResolvedValue({})
  de = catalogue('Übersicht')
  ja = catalogue('ホーム')
  vi.doMock('./i18n/de.json', de.load)
  vi.doMock('./i18n/ja.json', ja.load)
  const { useTranslation } = await import('./contexts/I18nContext')
  vi.doMock('./App', async importOriginal => ({
    ...await importOriginal<typeof import('./App')>(),
    default() {
      const { t, setLocale } = useTranslation()
      rendered.add(t.locale)
      pick = setLocale
      return <p>{t('nav.dashboard')}</p>
    },
  }))
})

afterEach(() => {
  unmount()
  history.replaceState(null, '', '/')
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  vi.useRealTimers()
  localStorage.clear()
})

async function start(locale = 'en') {
  localStorage.setItem('odin-locale', locale)
  await act(async () => { await import('./main') })
}

it('renders English immediately without requesting another catalogue', async () => {
  await start()
  expect(screen()).toBe('Dashboard')
  expect(de.load).not.toHaveBeenCalled()
  expect(ja.load).not.toHaveBeenCalled()
})

it('waits for the saved catalogue before creating the root and renders only once', async () => {
  await start('de')
  expect(ReactDOM.createRoot).not.toHaveBeenCalled()
  await act(async () => { de.finish(); await vi.dynamicImportSettled() })
  expect(screen()).toBe('Übersicht')
  act(() => vi.advanceTimersByTime(3000))
  expect(ReactDOM.createRoot).toHaveBeenCalledTimes(1)
})

it('starts in English on failure and keeps the saved language', async () => {
  api.mockResolvedValue({ language: 'de' })
  await start('de')
  await de.started
  await act(async () => { de.fail(); await vi.dynamicImportSettled() })
  expect(screen()).toBe('Dashboard')
  expect(saved()).toBe('de')
  expect(puts()).toEqual([])
})

it('starts after exactly three seconds and adopts a late catalogue without remounting', async () => {
  await start('de')
  act(() => vi.advanceTimersByTime(2999))
  expect(ReactDOM.createRoot).not.toHaveBeenCalled()
  act(() => vi.advanceTimersByTime(1))
  expect(screen()).toBe('Dashboard')
  expect(saved()).toBe('de')
  await act(async () => { de.finish(); await vi.dynamicImportSettled() })
  expect(screen()).toBe('Übersicht')
  expect(ReactDOM.createRoot).toHaveBeenCalledTimes(1)
})

it('keeps the current language until the server catalogue arrives', async () => {
  api.mockResolvedValue({ language: 'ja' })
  await start()
  expect(screen()).toBe('Dashboard')
  expect(saved()).toBe('en')
  await act(async () => { ja.finish(); await vi.dynamicImportSettled() })
  expect(screen()).toBe('ホーム')
  expect(saved()).toBe('ja')
  expect(puts()).toEqual([])
})

it('leaves both preferences alone on a failed server load', async () => {
  api.mockResolvedValue({ language: 'ja' })
  await start()
  await ja.started
  await act(async () => { ja.fail(); await vi.dynamicImportSettled() })
  expect(screen()).toBe('Dashboard')
  expect(saved()).toBe('en')
})

it('rejects a failed pick without saving and lets the same file be tried again', async () => {
  await start()
  const first = pick('de')
  await de.started
  de.fail()
  await expect(first).rejects.toThrow()
  expect(screen()).toBe('Dashboard')
  expect(saved()).toBe('en')
  expect(puts()).toEqual([])
  const retry = catalogue('Übersicht')
  vi.doMock('./i18n/de.json', retry.load)
  await act(async () => { const second = pick('de'); retry.finish(); await second })
  expect(screen()).toBe('Übersicht')
  expect(saved()).toBe('de')
  expect(puts()).toHaveLength(1)
})

it.each(['first', 'last'])('only saves the latest pick when the %s pick loads first', async order => {
  await start()
  const first = pick('de')
  const last = pick('ja')
  expect(saved()).toBe('en')
  expect(puts()).toEqual([])
  if (order === 'first') {
    await act(async () => { de.finish(); await first })
    expect(screen()).toBe('Dashboard')
    expect(puts()).toEqual([])
  }
  await act(async () => { ja.finish(); await last })
  if (order === 'last') await act(async () => { de.finish(); await first })
  expect(puts()).toEqual([['/settings/language', { method: 'PUT', body: '{"language":"ja"}' }]])
  expect(screen()).toBe('ホーム')
  expect(saved()).toBe('ja')
})

it('does not overwrite a server change when a timed-out catalogue arrives', async () => {
  api.mockResolvedValue({ language: 'ja' })
  await start('de')
  act(() => vi.advanceTimersByTime(3000))
  await ja.started
  await act(async () => { ja.finish(); await vi.dynamicImportSettled() })
  expect(screen()).toBe('ホーム')
  await act(async () => { de.finish(); await vi.dynamicImportSettled() })
  expect(screen()).toBe('ホーム')
  expect(saved()).toBe('ja')
})

it('restores the saved preference safely if its catalogue is still unavailable after a failed PUT', async () => {
  await start('de')
  act(() => vi.advanceTimersByTime(3000))
  const save = deferred<void>()
  api.mockReturnValueOnce(save.promise)
  const choice = pick('ja')
  await act(async () => { ja.finish(); await vi.dynamicImportSettled() })
  expect(screen()).toBe('ホーム')
  await act(async () => {
    save.reject(new Error('Denied'))
    await expect(choice).rejects.toThrow('Denied')
  })
  expect(screen()).toBe('Dashboard')
  expect(saved()).toBe('de')
  await act(async () => { de.finish(); await vi.dynamicImportSettled() })
  expect(screen()).toBe('Übersicht')
})

it('reports no error for an overtaken pick whose file fails later', async () => {
  await start()
  let first: Promise<void>
  act(() => { first = pick('de') })
  await de.started
  const second = pick('ja')
  await ja.started
  ja.finish()
  await act(() => second)
  de.fail()
  await act(async () => { await expect(first).resolves.toBeUndefined() })
  expect(screen()).toBe('ホーム')
  expect(saved()).toBe('ja')
})

it('still renders when the browser blocks site storage', async () => {
  const blocked = vi.spyOn(window, 'localStorage', 'get').mockImplementation(() => { throw new DOMException('Blocked', 'SecurityError') })
  try {
    await act(async () => { await import('./main') })
    expect(blocked).toHaveBeenCalled()
    expect(screen()).toBe('Dashboard')
  } finally { blocked.mockRestore() }
})

it('ignores a server catalogue that loads after an explicit choice', async () => {
  api.mockResolvedValue({ language: 'ja' })
  await start()
  await ja.started
  await act(async () => { const choice = pick('de'); de.finish(); await choice })
  await act(async () => { ja.finish(); await vi.dynamicImportSettled() })
  expect(screen()).toBe('Übersicht')
  expect(saved()).toBe('de')
})

it('does not apply a server catalogue after unmount', async () => {
  api.mockResolvedValue({ language: 'ja' })
  await start()
  await ja.started
  unmount()
  ja.finish()
  await vi.dynamicImportSettled()
  expect(saved()).toBe('en')
})

it('does not apply or save a user pick that loads after unmount', async () => {
  await start()
  const choice = pick('de')
  await de.started
  unmount()
  de.finish()
  await choice
  expect(saved()).toBe('en')
  expect(puts()).toEqual([])
})

it.each(['/login', '/setup', '/reset-password', '/tv', '/overlay/7'])('uses the browser locale at %s until entering the app', async path => {
  history.replaceState(null, '', path)
  vi.spyOn(navigator, 'language', 'get').mockReturnValue('de-DE')
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({ language: 'en' })))
  api.mockResolvedValue({ language: 'en' })
  await act(async () => { await import('./main') })
  await act(async () => { de.finish(); await vi.dynamicImportSettled() })
  expect(screen()).toBe('Übersicht')
  expect(api).not.toHaveBeenCalled()
  expect(saved()).toBeNull()
  expect(fetch).toHaveBeenCalledWith('/api/settings/language', expect.anything())
  await act(async () => {
    history.pushState(null, '', '/account')
    window.dispatchEvent(new PopStateEvent('popstate'))
  })
  expect(api).toHaveBeenCalledWith('/settings/language')
  expect(screen()).toBe('Dashboard')
  expect(saved()).toBe('en')
})

it('never renders a different language on login when the browser has a saved choice', async () => {
  history.replaceState(null, '', '/login')
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({ language: 'ja' })))
  api.mockResolvedValue({ language: 'ja' })
  await start('de')
  expect(screen()).toBe('')
  await act(async () => { de.finish(); await vi.dynamicImportSettled() })
  expect(screen()).toBe('Übersicht')
  expect(ja.load).not.toHaveBeenCalled()
  expect(fetch).not.toHaveBeenCalled()
  expect(api).not.toHaveBeenCalled()
  expect(saved()).toBe('de')
  expect([...rendered]).toEqual(['de'])
  await act(async () => {
    history.pushState(null, '', '/account')
    window.dispatchEvent(new PopStateEvent('popstate'))
  })
  await act(async () => { ja.finish(); await vi.dynamicImportSettled() })
  expect(screen()).toBe('ホーム')
  expect(saved()).toBe('ja')
})

it('uses a non-English farm language without storing it until a pick', async () => {
  history.replaceState(null, '', '/login')
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({ language: 'ja' })))
  await act(async () => { await import('./main') })
  await act(async () => { ja.finish(); await vi.dynamicImportSettled() })
  expect(screen()).toBe('ホーム')
  expect(saved()).toBeNull()
  await act(() => pick('en'))
  expect(saved()).toBe('en')
  expect(puts()).toEqual([])
})

it.each(['denied', 'offline', 'late'])('ignores a %s public language response', async outcome => {
  history.replaceState(null, '', '/tv')
  const request = deferred<Response>()
  vi.stubGlobal('fetch', vi.fn(() => request.promise))
  await act(async () => { await import('./main') })
  await act(async () => {
    if (outcome === 'late') vi.advanceTimersByTime(3001)
    if (outcome === 'offline') request.reject(new Error('offline'))
    else request.resolve(Response.json({ language: 'ja' }, { status: outcome === 'denied' ? 401 : 200 }))
  })
  expect(screen()).toBe('Dashboard')
  expect(location.pathname).toBe('/tv')
  expect(ja.load).not.toHaveBeenCalled()
  expect(saved()).toBeNull()
})

it.each([false, true])('allows a slow farm catalogue only while still before sign-in (left page: %s)', async left => {
  history.replaceState(null, '', '/login')
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({ language: 'ja' })))
  await act(async () => { await import('./main') })
  await ja.started
  act(() => vi.advanceTimersByTime(3001))
  if (left) {
    await act(async () => {
      history.pushState(null, '', '/account')
      window.dispatchEvent(new PopStateEvent('popstate'))
    })
  }
  await act(async () => { ja.finish(); await vi.dynamicImportSettled() })
  expect(screen()).toBe(left ? 'Dashboard' : 'ホーム')
  expect(saved()).toBeNull()
})
