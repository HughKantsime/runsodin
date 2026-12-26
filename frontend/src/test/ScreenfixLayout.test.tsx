// @vitest-environment node
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterAll, beforeAll, expect, it, vi } from 'vitest'
import { chromium, type Browser } from 'playwright'
import postcss from 'postcss'
import tailwind from '@tailwindcss/postcss'
import AttendedHoursSetting from '../components/admin/AttendedHoursSetting'
import DoneBeforeWindowCard from '../components/foundry/DoneBeforeWindowCard'
import { emptyAttendedHours } from '../utils/attendedHours'
import SpoolGrid from '../components/inventory/SpoolGrid'
import Spools from '../pages/inventory/Spools'
import RfidOnboarding from '../components/inventory/RfidOnboarding'
import { RfidMatches } from '../components/inventory/RfidMatchNotice'
import { EditSpoolModal } from '../components/inventory/SpoolEditModals'
import { getCurrentUser } from '../permissions'
import FoundryPage from '../components/foundry/Page'
import PrinterCard from '../components/foundry/PrinterCard'
import SlotTile from '../components/foundry/SlotTile'
import Modal from '../components/ui/Modal'
const theme = vi.hoisted(() => ({ foundry: false, phone: false }))
vi.mock('../hooks/themePreferences', () => ({ useFoundry: () => theme.foundry }))
vi.mock('../hooks/useMediaQuery', () => ({ useMediaQuery: () => theme.phone }))
vi.mock('../permissions', () => ({ canDo: () => true, getCurrentUser: vi.fn(() => ({ role: 'admin', group_id: null })) }))
vi.mock(import('../components/inventory/PurchaseEvidenceModal'), async importOriginal => ({
  ...await importOriginal(), default: () => null,
}))
let browser: Browser, css: string
const noop = () => {}
beforeAll(async () => {
  const from = resolve('src/index.css')
  css = (await postcss([tailwind()]).process(readFileSync(from, 'utf8'), { from })).css
  css += readFileSync('src/fjord-tokens.css', 'utf8') + readFileSync('src/fjord.css', 'utf8')
  browser = await chromium.launch({ headless: true })
}, 30000)
afterAll(async () => { await browser?.close() })
async function pageFor(ui: React.ReactNode, width: number, family: string, {
  height = 900, padding = 24, path = '/', hasTouch = false,
  client = new QueryClient({ defaultOptions: { queries: { enabled: false } } }),
} = {}) {
  theme.foundry = family === 'foundry'
  theme.phone = width < 640
  const html = renderToStaticMarkup(<QueryClientProvider client={client}><MemoryRouter initialEntries={[path]}>{ui}</MemoryRouter></QueryClientProvider>)
  const page = await browser.newPage({ viewport: { width, height }, hasTouch })
  await page.route('**/*', route => route.abort())
  await page.setContent(`<!doctype html><html data-theme-family="${family}"><head><style>${css}</style></head><body><main style="margin-left:${width >= 768 ? 256 : 0}px;padding:${padding}px">${html}</main></body></html>`)
  return page
}

const spoolViewports = [[320, 568], [375, 812], [390, 844], [667, 375], [844, 390]]
it.each(['classic', 'foundry', 'fjord'].flatMap(family => spoolViewports.map(([width, height]) => ({ family, width, height }))))(
  '$family match actions fit the card, checklist and dialog at $width × $height', async ({ family, width, height }) => {
    const client = new QueryClient({ defaultOptions: { queries: { enabled: false } } })
    const spools = [1, 2].map(id => ({ id, filament_name: 'PLA', status: 'active', org_write_allowed: true }))
    for (const filter of ['active', 'all']) client.setQueryData(['spools', filter, null], spools)
    client.setQueryData(['rfid-onboarding', null], [
      { spool_id: 1, outcome: 'created', possible_duplicate_spool_ids: [3], possible_opened_spool_ids: [4] },
      { spool_id: 2, outcome: 'bound', bound_event_id: 5 },
    ])
    const dialog = <RfidMatches orgId={null}><EditSpoolModal spool={spools[0]} onClose={noop} onSave={noop} /></RfidMatches>
    for (const [name, view, count] of [
      ['Spools', <Spools />, 3], ['checklist', <div className="p-4 md:p-6"><RfidOnboarding /></div>, 3], ['Edit Spool', dialog, 2],
    ] as const) {
      const page = await pageFor(<FoundryPage name="/spools">{view}</FoundryPage>, width, family,
        { height, padding: 0, path: '/spools', hasTouch: true, client })
      try {
        const buttons = page.getByRole('button', { name: /^(This is the sealed roll|Merge into spool|Not the sealed roll)/ })
        const rects = await buttons.evaluateAll(nodes => nodes.map(node => {
          const row = node.parentElement!.getBoundingClientRect()
          const { width, height, left, right, top, bottom } = node.getBoundingClientRect()
          return { width, height, left, right, top, bottom, rowLeft: row.left, rowRight: row.right }
        }))
        expect(rects).toHaveLength(count)
        for (const rect of rects) {
          expect(rect.width).toBeGreaterThanOrEqual(44)
          expect(rect.height).toBeGreaterThanOrEqual(44)
          expect(rect.left).toBeGreaterThanOrEqual(Math.max(0, rect.rowLeft))
          expect(rect.right).toBeLessThanOrEqual(Math.min(width, rect.rowRight))
        }
        for (const [i, a] of rects.entries()) {
          for (const b of rects.slice(i + 1)) {
            const gap = Math.max(a.left - b.right, b.left - a.right, a.top - b.bottom, b.top - a.bottom)
            expect(gap, name).toBeGreaterThanOrEqual(8)
          }
        }
        expect(await page.evaluate(() => document.documentElement.scrollWidth), name).toBeLessThanOrEqual(width)
      } finally { await page.close() }
    }
  })

it('keeps the Foundry Spools header inside a 320px page without any match notices', async () => {
  const page = await pageFor(<FoundryPage name="/spools"><Spools /></FoundryPage>, 320, 'foundry',
    { height: 568, padding: 0, path: '/spools', hasTouch: true })
  try {
    const actions = page.getByRole('button', { name: 'Add Spool', exact: true }).first()
    const right = await actions.evaluate(button => button.parentElement!.getBoundingClientRect().right)
    expect(right).toBeLessThanOrEqual(320)
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(320)
  } finally { await page.close() }
})

it('offers only the writable roll action to an operator at 375px', async () => {
  const client = new QueryClient({ defaultOptions: { queries: { enabled: false } } })
  client.setQueryData(['rfid-onboarding', null], [
    { spool_id: 1, outcome: 'created', possible_duplicate_spool_ids: [3] },
    { spool_id: 2, outcome: 'created', possible_duplicate_spool_ids: [4], org_write_allowed: false },
  ])
  await vi.mocked(getCurrentUser).withImplementation(() => ({ username: 'operator', role: 'operator' }), async () => {
    const page = await pageFor(<RfidOnboarding />, 375, 'classic', { height: 812, padding: 0, hasTouch: true, client })
    try {
      expect(await page.getByRole('button', { name: 'This is the sealed roll (#3)' }).isVisible()).toBe(true)
      const readOnly = page.getByRole('listitem').filter({ hasText: 'Possible sealed match: spool #4.' })
      expect(await readOnly.count()).toBe(1)
      expect(await readOnly.getByRole('button').count()).toBe(0)
    } finally { await page.close() }
  })
})
it.each(['classic', 'foundry'])('%s catalogue spool names fit three lines at 1440', async family => {
  const names = ['ASA-CF Black', 'Support for PLA/PETG Nature', 'TPU for AMS Orange', 'ASA Aero White']
  const page = await pageFor(<SpoolGrid spools={names.map((name, i) => ({ id: i, filament_brand: 'Bambu Lab', filament_name: name, filament_material: 'PLA', status: 'active' })) as any} sortBy="name" groupByPrinter={false} searchQuery="" selectedSpools={new Set()} onToggleSelect={noop} onLoad={noop} onUnload={noop} onUse={noop} onArchive={noop} onEdit={noop} onDry={noop} />, 1440, family)
  try {
    const sizes = await page.locator('h3 > span:first-child').evaluateAll(nodes => nodes.map(n => ({ name: n.textContent, client: n.clientHeight, scroll: n.scrollHeight })))
    expect(sizes).toHaveLength(4)
    for (const size of sizes) expect(size.scroll, size.name!).toBeLessThanOrEqual(size.client + 1)
  } finally { await page.close() }
})
it('Foundry cards with the same slot count stretch equally despite a wrapped heading', async () => {
  const slots = Array.from({ length: 4 }, (_, i) => ({ slot_number: i + 1, filament_type: 'PLA' }))
  const page = await pageFor(<div className="f-card-grid">{['Bench X1C - left shelf by the window', 'Bench P1S', 'Bench X1C'].map((name, i) => <div className="relative" key={name}><PrinterCard printer={{ id: i, name, model: 'X1C', filament_slots: slots } as any} /></div>)}</div>, 1440, 'foundry')
  try {
    const heights = await page.locator('.f-card').evaluateAll(nodes => nodes.map(n => n.getBoundingClientRect().height))
    expect(new Set(heights).size).toBe(1)
  } finally { await page.close() }
})
it.each(['', 'f-page'])('six compact material labels fit 57px tiles without ellipses (container=%s)', async className => {
  const page = await pageFor(<div className={className}><div style={{ width: 57 }}>{['ASA_CF', 'ASA_AERO', 'PET_CF', 'PPA_CF', 'PPS_CF', 'TPU_AMS'].map(code => <SlotTile key={code} variant="compact" slot={{ slot_number: 1, filament_type: code }} />)}</div></div>, 390, 'foundry')
  try {
    const sizes = await page.locator('.f-slot-label').evaluateAll(nodes => nodes.map(n => ({ label: n.textContent, client: n.clientWidth, scroll: n.scrollWidth })))
    expect(sizes.map(size => size.label)).toEqual(['ASA-CF', 'ASA Aero', 'PET-CF', 'PPA-CF', 'PPS-CF', 'TPU-AMS'])
    for (const size of sizes) expect(size.scroll, size.label!).toBeLessThanOrEqual(size.client)
  } finally { await page.close() }
})

// Exercise both grid branches and the sidebar's loss of usable width. A viewport
// breakpoint alone cannot guarantee the card width once the sidebar is present.
it.each(['classic', 'foundry'].flatMap(family => [false, true].map(grouped => ({ family, grouped }))))('$family spool cards keep 300px after the selection gutter (grouped=$grouped)', async ({ family, grouped }) => {
  for (const width of [390, 768, 1024, 1280, 1440]) {
    const spools = Array.from({ length: 6 }, (_, id) => ({ id, filament_name: 'Support for PLA/PETG Nature', status: 'active' }))
    const page = await pageFor(<SpoolGrid spools={spools as any} sortBy={grouped ? 'printer' : 'name'} groupByPrinter={grouped} searchQuery="" selectedSpools={new Set()} onToggleSelect={noop} onLoad={noop} onUnload={noop} onUse={noop} onArchive={noop} onEdit={noop} onDry={noop} />, width, family)
    try {
      const cards = await page.locator('.grid > .relative > .pl-7 > div').evaluateAll(nodes => nodes.map(n => n.getBoundingClientRect().width))
      expect(cards).toHaveLength(6)
      for (const card of cards) expect(card, `${family}, grouped=${grouped}, viewport=${width}`).toBeGreaterThanOrEqual(300)
      expect(await page.locator('body').evaluate(n => n.scrollWidth)).toBeLessThanOrEqual(width)
    } finally { await page.close() }
  }
})

it.each(['classic', 'foundry'])('%s modal close target stays inside the header and clear of wrapped titles', async family => {
  for (const width of [390, 1440]) {
    for (const alert of [false, true]) {
      for (const title of ['Filament name', 'Change the filament catalogue assignment for the printer beside the workshop window']) {
        const page = await pageFor(<div className={family === 'foundry' ? 'f-page' : undefined}><Modal isOpen onClose={noop} title={title} alert={alert}>Body</Modal></div>, width, family)
        try {
          const bounds = await page.getByLabel('Close', { exact: true }).evaluate(button => {
            const rect = (node: Element) => {
              const { top, right, bottom, left, width, height } = node.getBoundingClientRect()
              return { top, right, bottom, left, width, height }
            }
            return { button: rect(button), header: rect(button.parentElement!), title: rect(button.parentElement!.querySelector('h2')!) }
          })
          expect(bounds.button.width).toBeGreaterThanOrEqual(44)
          expect(bounds.button.height).toBeGreaterThanOrEqual(44)
          expect(bounds.button.left).toBeGreaterThanOrEqual(bounds.header.left)
          expect(bounds.button.right).toBeLessThanOrEqual(bounds.header.right)
          expect(bounds.button.top).toBeGreaterThanOrEqual(bounds.header.top)
          expect(bounds.button.bottom).toBeLessThanOrEqual(bounds.header.bottom)
          expect(bounds.title.right).toBeLessThanOrEqual(bounds.button.left)
          if (width === 390 && title.length > 20) {
            const lines = await page.locator('h2').evaluate(n => n.getBoundingClientRect().height / parseFloat(getComputedStyle(n).lineHeight))
            expect(lines).toBeGreaterThan(1)
          }
        } finally { await page.close() }
      }
    }
  }
})

it.each(['classic', 'foundry'].flatMap(family => [390, 1440].flatMap(width => [false, true].map(alert => ({ family, width, alert })))))(
  '$family modal geometry matches 27d98a59 at $width (alert=$alert)', async ({ family, width, alert }) => {
  const page = await pageFor(<div className={family === 'foundry' ? 'f-page' : undefined}><Modal isOpen onClose={noop} title="Filament name" alert={alert}>Body</Modal></div>, width, family)
  try {
    const geometry = await page.getByLabel('Close', { exact: true }).evaluate((button: HTMLButtonElement, sheet) => {
      const header = button.parentElement!
      const measure = () => {
        const origin = header.parentElement!.getBoundingClientRect()
        const rect = (node: Element) => {
          const { x, y, width, height } = node.getBoundingClientRect()
          return { x: x - origin.x, y: y - origin.y, width, height }
        }
        return { header: rect(header), body: rect(header.nextElementSibling!), button: rect(button), icon: rect(button.querySelector('svg')!) }
      }
      const current = measure()
      // Original classes from 27d98a59, under the same real theme CSS. Do not
      // force 20px: Foundry and Classic phone already supplied a 44px target.
      header.className = sheet
        ? 'flex items-center justify-between p-4 pb-2 shrink-0 border-b border-[var(--brand-card-border)]'
        : 'flex items-center justify-between p-4 sm:p-6 pb-0'
      button.className = 'text-[var(--brand-text-muted)] hover:text-[var(--brand-text-primary)]' + (sheet
        ? ' -mr-2 min-h-11 min-w-11 flex items-center justify-center' : '')
      return { current, original: measure() }
    }, width < 640 && !alert)
    expect(geometry.current.button.width).toBeGreaterThanOrEqual(44)
    expect(geometry.current.button.height).toBeGreaterThanOrEqual(44)
    expect(geometry.current.header).toEqual(geometry.original.header)
    expect(geometry.current.body).toEqual(geometry.original.body)
    if (family === 'foundry' || (width < 640 && !alert)) {
      expect(geometry.current).toEqual(geometry.original)
    }
  } finally { await page.close() }
})

it.each(['classic', 'foundry'])('%s attended-hours cards and controls fit at 390px', async family => {
  const hours = emptyAttendedHours()
  hours.enabled = true
  hours.weekly.mon = [['09:00', '24:00']]
  const now = Date.UTC(2099, 0, 1, 12)
  const cfg = { farm_timezone_effective: { zone: 'America/New_York' }, attended_hours: hours,
    attended_hours_window: { start: new Date(now).toISOString(), end: new Date(now + 3600000).toISOString(), active: true } }
  const client = new QueryClient({ defaultOptions: { queries: { enabled: false } } })
  client.setQueryData(['config'], cfg)
  const page = await pageFor(<div className={family === 'foundry' ? 'f-page' : undefined}>
    <QueryClientProvider client={client}>
      <AttendedHoursSetting config={cfg} />
      {family === 'foundry' && <DoneBeforeWindowCard printers={[]} now={now} />}
    </QueryClientProvider>
  </div>, 390, family)
  try {
    expect(await page.getByLabel('Until midnight').isChecked()).toBe(true)
    if (family === 'foundry') expect(await page.getByTestId('done-before-window-card').count()).toBe(1)
    const overflow = await page.locator('fieldset,fieldset input,fieldset button,.f-done-window,.f-done-window-trigger').evaluateAll(nodes => nodes
      .filter(n => n.getBoundingClientRect().left < 0 || n.getBoundingClientRect().right > innerWidth ||
        n.scrollWidth > n.clientWidth + 1).map(n => n.getAttribute('aria-label') || n.tagName))
    expect(overflow).toEqual([])
  } finally { await page.close() }
})
