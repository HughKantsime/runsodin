import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, test, vi } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { memo } from 'react'
import { BrandingProvider, useBranding, useBrandingUpdate } from './BrandingContext'
import OdinMark from './components/layout/OdinMark'

const stock = { app_name: 'O.D.I.N.', logo_url: null, favicon_url: null }
const neutralIcon = '/favicon-neutral.svg'
const response = (data: unknown, ok = true) => ({ ok, json: async () => data })
const icons = () => [...document.querySelectorAll<HTMLLinkElement>('link[rel~="icon"]')]

function BrandName() {
  const branding = useBranding()
  return <span data-testid="brand-name" data-logo={branding.logo_url}>{branding.app_name}</span>
}

test.each([
  ['changing groups', 8],
  ['signing out', null],
] as const)('removes the old organization immediately when %s', async (_, groupId) => {
  let finish!: (value: Response) => void
  const delayed = new Promise<Response>(resolve => { finish = resolve })
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url === '/api/branding') return Response.json({ app_name: 'Global', logo_url: '/global.png' })
    if (url === '/api/orgs/7/settings') return Response.json({ branding_app_name: 'First', branding_logo_url: '/first.png' })
    return delayed
  }))
  const { rerender } = render(<BrandingProvider groupId={7} licensed><BrandName /></BrandingProvider>)
  const name = await screen.findByText('First')
  expect(name).toHaveAttribute('data-logo', '/first.png')
  rerender(<BrandingProvider groupId={groupId} licensed><BrandName /></BrandingProvider>)
  expect(name).toHaveTextContent('Global')
  expect(name).toHaveAttribute('data-logo', '/global.png')
  expect(document.title).toBe('Global Print Farm Management')
  await act(async () => { finish(Response.json({ branding_app_name: 'Second' })) })
  expect(name).toHaveTextContent(groupId === 8 ? 'Second' : 'Global')
})

test('a licence downgrade cannot leave cached custom branding on the signed-out page', async () => {
  const fetcher = vi.fn()
    .mockResolvedValueOnce(Response.json({ app_name: 'Licensed workshop', logo_url: '/custom.png' }))
    .mockResolvedValueOnce(Response.json(stock))
  vi.stubGlobal('fetch', fetcher)
  const { rerender } = render(<BrandingProvider principalId={1} groupId={null} licensed><BrandName /><UpdateButtons /></BrandingProvider>)
  const name = await screen.findByText('Licensed workshop')
  fireEvent.click(screen.getByText('Set logo'))
  expect(name).toHaveAttribute('data-logo', '/custom-logo.png')
  rerender(<BrandingProvider groupId={null} licensed={false}><BrandName /></BrandingProvider>)
  expect(name).toHaveTextContent(stock.app_name)
  expect(name).not.toHaveAttribute('data-logo')
  expect(document.title).toBe('O.D.I.N. Print Farm Management')
  await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2))
  expect(name).toHaveTextContent(stock.app_name)
  expect(name).not.toHaveAttribute('data-logo')
})

test('retries a failed global request on the next principal change and then reuses it', async () => {
  const fetcher = vi.fn().mockResolvedValueOnce(new Response(null, { status: 503 }))
    .mockResolvedValueOnce(Response.json({ app_name: 'Recovered' }))
  vi.stubGlobal('fetch', fetcher)
  const { rerender } = render(<BrandingProvider groupId={null}><BrandName /></BrandingProvider>)
  await screen.findByText('O.D.I.N.')
  await act(async () => { rerender(<BrandingProvider principalId={1} groupId={null}><BrandName /></BrandingProvider>) })
  expect(screen.getByTestId('brand-name')).toHaveTextContent('Recovered')
  await act(async () => { rerender(<BrandingProvider groupId={null}><BrandName /></BrandingProvider>) })
  expect(fetcher).toHaveBeenCalledTimes(2)
})

function loadPageIcons() {
  const html = readFileSync(resolve(__dirname, '../index.html'), 'utf8')
  const page = new DOMParser().parseFromString(html, 'text/html')
  page.querySelectorAll('link[rel~="icon"]').forEach(link => document.head.appendChild(link.cloneNode(true)))
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  document.title = ''
  icons().forEach(link => link.remove())
})

test.each(['/api/branding', '/api/auth/me', '/api/license', '/api/orgs/7/settings'])(
  'withholds the ODIN mark while %s is pending on a white-labelled install', async pendingUrl => {
    loadPageIcons()
    let release!: (value: unknown) => void
    const delayed = new Promise(resolve => { release = resolve })
    const replies: Record<string, ReturnType<typeof response>> = {
      '/api/branding': response(pendingUrl === '/api/branding' ? { ...stock, app_name: 'Custom farm' } : stock),
      '/api/auth/me': response({ group_id: 7 }),
      '/api/license': response({ features: ['branding'] }),
      '/api/orgs/7/settings': response({ branding_app_name: 'Custom farm' }),
    }
    const fetcher = vi.fn(async (url: string) => url === pendingUrl ? delayed : replies[url])
    vi.stubGlobal('fetch', fetcher)
    render(<BrandingProvider><OdinMark /></BrandingProvider>)
    await waitFor(() => expect(fetcher.mock.calls.some(([url]) => url === pendingUrl)).toBe(true))
    expect(screen.queryByTestId('odin-mark')).not.toBeInTheDocument()
    for (const link of icons()) expect(link).toHaveAttribute('href', neutralIcon)
    await act(async () => { release(replies[pendingUrl]); await delayed })
    expect(screen.queryByTestId('odin-mark')).not.toBeInTheDocument()
    expect(document.title).toBe('Custom farm Print Farm Management')
    for (const link of icons()) expect(link).toHaveAttribute('href', neutralIcon)
  },
)

test('shows the stock mark only after branding resolves', async () => {
  let release!: (value: unknown) => void
  const delayed = new Promise(resolve => { release = resolve })
  vi.stubGlobal('fetch', vi.fn(async (url: string) => url === '/api/branding' ? delayed : response({}, false)))
  render(<BrandingProvider><OdinMark /></BrandingProvider>)
  expect(screen.queryByTestId('odin-mark')).not.toBeInTheDocument()
  await act(async () => { release(response(stock)); await delayed })
  expect(screen.getByTestId('odin-mark')).toBeInTheDocument()
})

test('a failed branding request completes the existing stock fallback', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => { throw new Error('Unavailable') }))
  render(<BrandingProvider><OdinMark /></BrandingProvider>)
  expect(await screen.findByTestId('odin-mark')).toBeInTheDocument()
})

test('the initial HTML has neutral tab icons until branding resolves', () => {
  loadPageIcons()
  expect(icons()).toHaveLength(2)
  for (const link of icons()) expect(link).toHaveAttribute('href', neutralIcon)
})

test('the initial HTML has a neutral title until branding resolves', () => {
  const html = readFileSync(resolve(__dirname, '../index.html'), 'utf8')
  const page = new DOMParser().parseFromString(html, 'text/html')
  expect(page.title).toBe('Loading…')
})

test.each(['/api/branding', '/api/auth/me', '/api/license', '/api/orgs/7/settings'])(
  'withholds the stock name from context consumers while %s is pending', async pendingUrl => {
    let release!: (value: unknown) => void
    const delayed = new Promise(resolve => { release = resolve })
    const replies: Record<string, ReturnType<typeof response>> = {
      '/api/branding': response(pendingUrl === '/api/branding' ? { ...stock, app_name: 'Custom farm' } : stock),
      '/api/auth/me': response({ group_id: 7 }),
      '/api/license': response({ features: ['branding'] }),
      '/api/orgs/7/settings': response({ branding_app_name: 'Custom farm' }),
    }
    const fetcher = vi.fn(async (url: string) => url === pendingUrl ? delayed : replies[url])
    vi.stubGlobal('fetch', fetcher)
    render(<BrandingProvider><BrandName /></BrandingProvider>)
    await waitFor(() => expect(fetcher.mock.calls.some(([url]) => url === pendingUrl)).toBe(true))
    expect(screen.getByTestId('brand-name')).toBeEmptyDOMElement()
    await act(async () => { release(replies[pendingUrl]); await delayed })
    expect(screen.getByTestId('brand-name')).toHaveTextContent('Custom farm')
  },
)

test('unrelated provider renders do not notify branding consumers', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => url === '/api/branding' ? response(stock) : response({}, false)))
  const rendered = vi.fn()
  const Consumer = memo(function Consumer() {
    const branding = useBranding()
    rendered(branding)
    return <span>{branding.app_name}</span>
  })
  const { rerender } = render(<BrandingProvider><Consumer /></BrandingProvider>)
  await screen.findByText('O.D.I.N.')
  const count = rendered.mock.calls.length
  rerender(<BrandingProvider><Consumer /></BrandingProvider>)
  expect(rendered).toHaveBeenCalledTimes(count)
})

test('a mark outside the provider retains the stock context fallback', () => {
  render(<OdinMark />)
  expect(screen.getByTestId('odin-mark')).toBeInTheDocument()
})

test('a partial confirmed update keeps the name neutral until a failed load resolves', async () => {
  let reject!: (reason: Error) => void
  const delayed = new Promise((_resolve, rejectPromise) => { reject = rejectPromise })
  vi.stubGlobal('fetch', vi.fn(() => delayed))
  render(<BrandingProvider><BrandName /><UpdateButtons /></BrandingProvider>)
  fireEvent.click(screen.getByText('Set logo'))
  expect(screen.getByTestId('brand-name')).toBeEmptyDOMElement()
  await act(async () => { reject(new Error('Unavailable')) })
  expect(screen.getByTestId('brand-name')).toHaveTextContent('O.D.I.N.')
})

test.each([
  ['custom name', { ...stock, app_name: 'Custom farm' }, neutralIcon],
  ['custom logo', { ...stock, logo_url: '/custom-logo.png' }, neutralIcon],
  ['custom favicon', { ...stock, app_name: 'Custom farm', favicon_url: '/custom-icon.png' }, '/custom-icon.png'],
  ['stock branding', stock, '/favicon.svg'],
])('selects both browser icon candidates for %s', async (_label, brand, expected) => {
  loadPageIcons()
  vi.stubGlobal('fetch', vi.fn(async (url: string) => url === '/api/branding' ? response(brand) : response({}, false)))
  render(<BrandingProvider><OdinMark /></BrandingProvider>)
  await waitFor(() => expect(document.title).toBe(`${brand.app_name} Print Farm Management`))
  expect(icons()).toHaveLength(2)
  for (const link of icons()) {
    const fallback = expected === '/favicon.svg' && link.rel === 'alternate icon'
    expect(link).toHaveAttribute('href', fallback ? '/favicon-32.png' : expected)
  }
})

function UpdateButtons() {
  const update = useBrandingUpdate()
  return <>
    <button onClick={() => update({ favicon_url: null })}>Remove favicon</button>
    <button onClick={() => update(stock)}>Restore stock</button>
    <button onClick={() => update({ logo_url: '/custom-logo.png' })}>Set logo</button>
  </>
}

test('favicon removal and confirmed identity changes update all icon candidates', async () => {
  loadPageIcons()
  vi.stubGlobal('fetch', vi.fn(async (url: string) => url === '/api/branding'
    ? response({ ...stock, app_name: 'Custom farm', favicon_url: '/custom-icon.png' }) : response({}, false)))
  render(<BrandingProvider><UpdateButtons /></BrandingProvider>)
  await waitFor(() => expect(icons()[0]).toHaveAttribute('href', '/custom-icon.png'))
  fireEvent.click(screen.getByText('Remove favicon'))
  for (const link of icons()) expect(link).toHaveAttribute('href', neutralIcon)
  fireEvent.click(screen.getByText('Restore stock'))
  expect(icons().map(link => link.getAttribute('href'))).toEqual(['/favicon.svg', '/favicon-32.png'])
  fireEvent.click(screen.getByText('Set logo'))
  for (const link of icons()) expect(link).toHaveAttribute('href', neutralIcon)
})
