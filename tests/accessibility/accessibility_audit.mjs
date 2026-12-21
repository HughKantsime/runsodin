import fs from 'node:fs'
import path from 'node:path'
import { createRequire } from 'node:module'
import { fixtureResponse } from './fixture_response.mjs'
import { scanMainRegion } from './scroll_main.mjs'
import { fjordSettingsTab } from './settings_tab.mjs'

const requireFromFrontend = createRequire(new URL('../../frontend/package.json', import.meta.url))
const AxeBuilder = requireFromFrontend('@axe-core/playwright').default
const { chromium } = requireFromFrontend('@playwright/test')

const baseURL = process.env.EDU_FRONTEND_URL || 'http://127.0.0.1:4173'
const parsedBaseURL = new URL(baseURL)
if (parsedBaseURL.protocol !== 'http:' || !['localhost', '127.0.0.1'].includes(parsedBaseURL.hostname)) throw new Error('Accessibility audits require a local preview')
const selectedRows = new Set((process.env.EDU_ACCESSIBILITY_ROWS || '').split(',').filter(Boolean))
const output = process.env.EDU_ACCESSIBILITY_OUTPUT || 'artifacts/accessibility-raw.json'
const fixtureRoot = new URL('./fixtures/', import.meta.url)

function loadFixture(name, seen = new Set()) {
  if (seen.has(name)) throw new Error(`fixture include cycle: ${[...seen, name].join(' -> ')}`)
  const document = JSON.parse(fs.readFileSync(new URL(name, fixtureRoot), 'utf8'))
  const nextSeen = new Set([...seen, name])
  const inherited = Object.assign(
    {},
    ...(document.$include || []).map(included => loadFixture(included, nextSeen)),
  )
  return { ...inherited, ...Object.fromEntries(Object.entries(document).filter(([key]) => !key.startsWith('$'))) }
}

// The server's default matrix (core/rbac_policy.py), kept equal by tests/test_contracts/test_accessibility_permissions_fixture.py.
const defaultPermissions = JSON.parse(fs.readFileSync(new URL('./default_permissions.json', import.meta.url), 'utf8'))
const fixtureDocuments = new Map()
function fixtureDocument(name) {
  if (!fixtureDocuments.has(name)) fixtureDocuments.set(name, loadFixture(name))
  return fixtureDocuments.get(name)
}

const rows = [
  { id: 'A01', route: '/login', fixture: 'anonymous.json', personas: ['anonymous'], themes: ['dark', 'high-contrast'], viewports: [[1440, 900], [390, 844]] },
  { id: 'A02', route: '/', fixture: 'fleet.json', personas: ['admin', 'operator', 'viewer'], themes: ['dark', 'light', 'high-contrast'], viewports: [[1440, 900], [768, 1024], [390, 844]] },
  { id: 'A03', routes: ['/printers', '/printers/1'], fixture: 'printer-cards.json', personas: ['operator', 'viewer'], themes: ['dark', 'high-contrast'], viewports: [[1440, 900], [768, 1024], [390, 844]] },
  { id: 'A04', route: '/jobs', fixture: 'jobs.json', personas: ['admin', 'operator', 'viewer'], themes: ['dark', 'light', 'high-contrast'], viewports: [[1440, 900], [390, 844]] },
  { id: 'A05', route: '/upload', fixture: 'jobs.json', personas: ['operator'], themes: ['dark', 'high-contrast'], viewports: [[1440, 900], [390, 844]] },
  { id: 'A06', route: '/settings', tab: 'Access', fixture: 'admin.json', personas: ['admin'], themes: ['light', 'high-contrast'], viewports: [[1440, 900], [390, 844]] },
  { id: 'A07', route: '/settings', tab: 'System', fixture: 'admin.json', personas: ['admin'], themes: ['dark', 'high-contrast'], viewports: [[1440, 900], [390, 844]] },
  { id: 'A08', route: '/education-reports', fixture: 'reports.json', personas: ['admin', 'operator'], themes: ['dark', 'high-contrast'], viewports: [[1440, 900], [390, 844]] },
  { id: 'A25', route: '/settings', tab: 'Integrations', fixture: 'audit-integrity.json', personas: ['admin'], themes: ['dark', 'high-contrast'], viewports: [[1440, 900], [390, 844]] },
]

function fixture(name, method, path, persona) {
  const role = persona === 'anonymous' ? 'viewer' : persona
  const values = fixtureDocument(name)
  const key = `${method} ${path}`
  return fixtureResponse(values, key, role, defaultPermissions)
}

async function handleApiRoute(route, fixtureName, persona, unexpected, requests) {
  const url = new URL(route.request().url())
  const method = route.request().method()
  requests.push(`${method} ${url.pathname}${url.search}`)
  const response = fixture(fixtureName, method, url.pathname, persona)
  if (!response.declared) unexpected.push(`UNDECLARED ${method} ${url.pathname}${url.search}`)
  await route.fulfill({ status: response.status, contentType: 'application/json', body: JSON.stringify(response.body) })
}

async function preparePage(page, fixtureName, persona, theme, unexpected, requests, family = 'classic') {
  await page.addInitScript(({ selectedTheme, selectedFamily }) => {
    localStorage.setItem('odin-theme', selectedTheme)
    localStorage.setItem('odin-theme-family', selectedFamily)
  }, { selectedTheme: theme, selectedFamily: family })
  await page.route('**/*', route => new URL(route.request().url()).origin === parsedBaseURL.origin ? route.continue() : route.abort())
  await page.route('**/api/**', route => handleApiRoute(route, fixtureName, persona, unexpected, requests))
}

async function motionAndTargetMetrics(page, checkMotion, mobile) {
  return page.evaluate(({ shouldCheckMotion, isMobile }) => {
    const parseDuration = value => value.split(',').reduce((max, part) => {
      const text = part.trim()
      const milliseconds = text.endsWith('ms') ? Number.parseFloat(text) : Number.parseFloat(text) * 1000
      return Number.isFinite(milliseconds) ? Math.max(max, milliseconds) : max
    }, 0)
    let longestMotionMs = 0
    if (shouldCheckMotion) {
      for (const element of document.querySelectorAll('*')) {
        const style = getComputedStyle(element)
        longestMotionMs = Math.max(longestMotionMs, parseDuration(style.animationDuration), parseDuration(style.transitionDuration))
      }
    }
    const selector = isMobile
      ? 'header button, nav a, nav button, button[type="submit"], label[for="file-upload"]'
      : 'button[type="submit"], label[for="file-upload"]'
    const sizes = [...document.querySelectorAll(selector)]
      .filter(element => {
        const style = getComputedStyle(element)
        const box = element.getBoundingClientRect()
        return style.visibility !== 'hidden' && style.display !== 'none' && box.width > 0 && box.height > 0
      })
      .map(element => {
        const box = element.getBoundingClientRect()
        return { name: element.getAttribute('aria-label') || element.textContent?.trim().slice(0, 60) || element.tagName, width: box.width, height: box.height }
      })
    return {
      longestMotionMs,
      targetSizes: {
        measured: sizes.length,
        below24: sizes.filter(size => size.width < 24 || size.height < 24),
        below44: sizes.filter(size => size.width < 44 || size.height < 44).length,
      },
    }
  }, { shouldCheckMotion: checkMotion, isMobile: mobile })
}

const browser = await chromium.launch({ headless: true, args: ['--no-sandbox'] })
const results = []
// Reuse each page's personas, fixtures and viewport assertions in both Fjord modes.
const fjordRows = ['A02', 'A03', 'A04', 'A06', 'A07']
const fjordReviewRows = [
  { id: 'A10', route: '/alerts', fixture: 'fjord.json', ready: 'All' },
  { id: 'A11', route: '/products', fixture: 'fjord.json', ready: 'New Product' },
  { id: 'A12', route: '/archives', fixture: 'fjord.json', ready: 'Fjord archive' },
  { id: 'A13', route: '/analytics', fixture: 'fjord.json', ready: 'Revenue vs Cost' },
  { id: 'A14', route: '/spools', fixture: 'fjord.json' },
  { id: 'A15', route: '/models', fixture: 'fjord.json' },
  { id: 'A16', route: '/maintenance', fixture: 'fjord.json' },
  { id: 'A17', route: '/orders', fixture: 'fjord.json' },
  { id: 'A18', route: '/settings', tab: 'Integrations', fixture: 'fjord.json', ready: 'Add Webhook' },
  { id: 'A19', route: '/settings', tab: 'Vigil AI', fixture: 'fjord.json', ready: 'Detachment' },
  { id: 'A20', route: '/settings', tab: 'Logs', fixture: 'fjord.json', ready: 'No log lines' },
  { id: 'A21', route: '/settings', tab: 'Branding', fixture: 'fjord.json', ready: 'App Identity' },
  // GET /license includes Education's tier-defined email_notifications even for older keys.
  { id: 'A22', route: '/settings', tab: 'Notifications', fixture: 'fjord.json', ready: 'SMTP Host' },
  { id: 'A23', route: '/settings', tab: 'Filaments', fixture: 'fjord.json' },
  { id: 'A24', route: '/settings', tab: 'License', fixture: 'license-selection.json', ready: 'Finishing current print' },
].map(row => ({ ...row, personas: ['admin'], family: 'fjord', themes: ['light', 'dark'], viewports: [[1440, 900], [390, 844]] }))
const runs = [
  ...fjordReviewRows,
  ...fjordReviewRows.filter(row => ['A19', 'A21'].includes(row.id)).flatMap(row => [
    { ...row, family: 'classic' },
    { ...row, family: 'foundry', themes: ['dark'] }, // Light mode uses Classic.
  ]),
  ...rows.flatMap(row => [row, ...(fjordRows.includes(row.id) ? [{ ...row, family: 'fjord', themes: ['light', 'dark'] }] : [])]),
  { id: 'A09', route: '/settings', tab: 'General', fixture: 'admin.json', personas: ['admin'], family: 'fjord', themes: ['light', 'dark'], viewports: [[1440, 900], [390, 844]] },
]
for (const row of runs) {
  const family = row.family || 'classic'
  if (selectedRows.size && !selectedRows.has(row.id)) continue
  for (const routePath of row.routes || [row.route]) {
  for (const persona of row.personas) {
    for (const theme of row.themes) {
      for (const [width, height] of row.viewports) {
        const context = await browser.newContext({ viewport: { width, height }, reducedMotion: (family === 'fjord' || ['A02', 'A04', 'A06', 'A07'].includes(row.id)) ? 'reduce' : 'no-preference' })
        const page = await context.newPage()
        const consoleErrors = []
        const expectedConsoleErrors = []
        const unexpected = []
        const requests = []
        page.on('console', message => {
          if (message.type() !== 'error') return
          if (persona === 'anonymous' && message.text().includes('401 (Unauthorized)')) expectedConsoleErrors.push(message.text())
          else consoleErrors.push(message.text())
        })
        page.on('pageerror', error => consoleErrors.push(String(error)))
        await preparePage(page, row.fixture, persona, theme, unexpected, requests, family)
        const finding = { id: row.id, route: routePath, fixture: row.fixture, persona, theme, family, viewport: `${width}x${height}`, axeFindings: [], serious: [], assertions: [], consoleErrors, expectedConsoleErrors, unexpected, requests }
        try {
          await page.goto(`${baseURL}${routePath}`, { waitUntil: 'domcontentloaded' })
          if (theme === 'high-contrast') {
            await page.evaluate(() => document.documentElement.classList.add('high-contrast'))
          }
          await page.waitForTimeout(250)
          if (family === 'fjord') {
            finding.assertions.push({ name: 'Fjord family and appearance applied', pass: await page.evaluate(mode => document.documentElement.dataset.themeFamily === 'fjord' && document.documentElement.classList.contains('light') === (mode === 'light'), theme) })
            await page.keyboard.press('Tab')
            finding.assertions.push({ name: 'skip link is first focus target', pass: await page.evaluate(() => document.activeElement?.textContent?.trim() === 'Skip to content') })
            await page.keyboard.press('Enter')
            finding.assertions.push({ name: 'skip link focuses main content', pass: await page.evaluate(() => document.activeElement?.id === 'main-content') })
          }
          if (row.tab) {
            if (family === 'fjord') {
              const tab = fjordSettingsTab(page, row.tab)
              await tab.click()
              finding.assertions.push({ name: 'requested Settings tab is active', pass: await tab.getAttribute('data-scrolltab-active') === 'true' })
            } else {
              const tab = page.getByRole('button', { name: row.tab, exact: true })
              if (await tab.count()) await tab.first().click()
            }
            await page.waitForTimeout(100)
          }
          if (row.id === 'A06') {
            await page.getByRole('button', { name: /Quotas & Restrictions/i }).click()
            await page.waitForTimeout(100)
          }
          if (row.id === 'A25') {
            const card = page.getByRole('region', { name: 'Audit security' })
            await card.getByLabel('Export from', { exact: true }).fill('2026-11-01')
            await card.getByLabel('Export through', { exact: true }).fill('2026-11-05')
            await card.getByRole('button', { name: 'Verify audit chain', exact: true }).click()
            await card.getByRole('button', { name: 'Edit SOC', exact: true }).click()
            const buttons = ['Verify audit chain', 'Initialize audit keyring', 'Acknowledge SOC', 'Edit SOC', 'Delete SOC', 'Save destination', 'Cancel edit']
            for (const [role, name] of [...buttons.map(name => ['button', name]), ['link', 'Download signed JSON Lines']]) {
              const box = await card.getByRole(role, { name, exact: true }).boundingBox()
              finding.assertions.push({ name: `${name} has a visible 24px target`, pass: !!box && box.width >= 24 && box.height >= 24 })
            }
          }
          if (family === 'fjord' && row.tab === 'Logs') {
            await page.getByLabel('I acknowledge logs may contain controlled part names and details.').check()
          }
          if (row.ready) await page.getByText(row.ready, { exact: true }).first().waitFor()
          if (row.id === 'A19') {
            for (const name of ['Auto-pause', 'Collect data']) {
              const box = await page.getByRole('checkbox', { name, exact: true }).first().boundingBox()
              finding.assertions.push({ name: `${name} has a visible 24px target`, pass: !!box && box.width >= 24 && box.height >= 24 })
            }
          }
          if (row.id === 'A21') {
            for (const name of ['Identity', 'Sidebar', 'Content', 'Typography']) {
              const tab = page.locator('main').getByRole('button', { name, exact: true }).first()
              finding.assertions.push({ name: `Branding tab named ${name}`, pass: await tab.isVisible() })
            }
          }
          if (family === 'fjord' && row.tab === 'Notifications') {
            const host = page.getByLabel('SMTP Host')
            finding.assertions.push({ name: 'SMTP fields are inert while delivery is off', pass: await host.evaluate(input => Boolean(input.closest('[inert]'))) })
          }
          const analyze = () => new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21aa', 'wcag22aa']).analyze()
          const scans = family === 'fjord' ? await scanMainRegion(page, analyze) : [{ scrollTop: 0, result: await analyze() }]
          finding.scrollPositions = scans.map(scan => scan.scrollTop)
          finding.axeFindings = scans.flatMap(({ scrollTop, result }) => result.violations.map(item => ({
            id: item.id,
            impact: item.impact,
            scrollTop,
            nodes: item.nodes.map(node => ({ target: node.target })),
          })))
          finding.serious = finding.axeFindings.filter(item => ['serious', 'critical'].includes(item.impact))
          finding.assertions.push({ name: 'page heading', pass: await page.locator('h1').count() > 0 })
          finding.assertions.push({ name: 'main landmark', pass: await page.locator('main').count() > 0 })
          if (row.id === 'A01') {
            finding.assertions.push({ name: 'login form and submit action', pass: await page.locator('form').count() > 0 && await page.getByRole('button', { name: /sign in/i }).count() > 0 })
            finding.assertions.push({ name: 'username label', pass: await page.getByLabel(/username/i).count() > 0 })
            finding.assertions.push({ name: 'password label', pass: await page.getByLabel(/password/i).count() > 0 })
          }
          if (row.id === 'A02') finding.assertions.push({ name: 'dashboard navigation', pass: await page.locator('nav').count() > 0 })
          if (row.id === 'A03') {
            const expectedHeading = routePath.endsWith('/1') ? /EDU Printer/i : /Printers/i
            finding.assertions.push({ name: 'printer surface ready', pass: await page.getByRole('heading', { name: expectedHeading }).count() > 0 })
            if (routePath === '/printers') {
              await page.locator('[data-testid="filament-slot-grid"]').first().waitFor()
              const contrast = await new AxeBuilder({ page }).include('[data-testid="printer-card"]').withRules(['color-contrast']).analyze()
              finding.cardContrast = { violations: contrast.violations, incomplete: contrast.incomplete, passes: contrast.passes.map(rule => ({ id: rule.id, nodes: rule.nodes.length })) }
              finding.assertions.push({ name: 'printer card and slots axe colour contrast', pass: contrast.violations.length === 0 && contrast.passes.some(rule => rule.id === 'color-contrast') })
              const layout = await page.locator('[data-testid="filament-slot-grid"]').first().evaluate(grid => {
                const tiles = [...grid.querySelectorAll('[data-testid="filament-slot"]')]
                const labels = [...grid.querySelectorAll('.slot-label')]
                const boxes = tiles.map(tile => tile.getBoundingClientRect())
                return {
                  columns: getComputedStyle(grid).gridTemplateColumns.split(' ').length,
                  width: grid.getBoundingClientRect().width,
                  labels: labels.length,
                  failures: labels.map(label => {
                    const style = getComputedStyle(label), box = label.getBoundingClientRect(), tile = label.closest('[data-testid="filament-slot"]').getBoundingClientRect()
                    const preset = label.textContent.startsWith('preset: ')
                    const lineLimit = preset ? 1 : 2
                    // Presets intentionally have clipped horizontal overflow; their visible box must still fit.
                    const wrapping = preset
                      ? style.whiteSpace === 'nowrap' && style.textOverflow === 'ellipsis'
                      // A clamped label's hidden remainder can measure a few px past its box at the
                      // high-contrast 500 weight; the visible box is bounded by height and inside.
                      : style.webkitLineClamp === '2' && label.scrollWidth <= label.clientWidth + 4
                    const checks = { title: label.title === label.textContent, wrapping, overflow: style.overflow === 'hidden',
                      height: box.height <= parseFloat(style.lineHeight) * lineLimit + 1, inside: box.left >= tile.left && box.right <= tile.right + 1 }
                    return Object.values(checks).every(Boolean) ? null : { text: label.textContent.slice(0, 40), checks,
                      height: box.height, lineHeight: style.lineHeight, scrollWidth: label.scrollWidth, clientWidth: label.clientWidth }
                  }).filter(Boolean),
                  noOverlap: boxes.every((box, index) => boxes.every((other, otherIndex) => index === otherIndex || box.right <= other.left + 1 || other.right <= box.left + 1 || box.bottom <= other.top + 1 || other.bottom <= box.top + 1)),
                }
              })
              finding.slotLayout = layout
              layout.bounded = layout.failures.length === 0
              finding.assertions.push({ name: 'slot materials bounded to two lines, presets to one, with full titles and no neighbour overlap', pass: layout.labels >= 6 && layout.bounded && layout.noOverlap })
              finding.assertions.push({ name: 'columns adapt to card width (two below 420px, otherwise four)', pass: layout.columns === (layout.width >= 420 ? 4 : 2) })
              for (const text of ['Progress unknown', 'Time remaining unknown', 'Reported speed unknown', 'Printer speed mode unknown', 'Data']) {
                finding.assertions.push({ name: `contrast fixture renders ${text}`, pass: await page.getByText(text, { exact: true }).count() > 0 })
              }
              // Design-review captures only on request: validation evidence keeps the
              // failure-only screenshot rule, since the artifact scan rejects unreviewed images.
              if (process.env.ODIN_A11Y_CARD_SCREENSHOTS === '1') {
                const screenshotDir = path.join(path.dirname(output), 'accessibility-screenshots')
                fs.mkdirSync(screenshotDir, { recursive: true })
                const screenshotPath = path.join(screenshotDir, `A03-card-${family}-${persona}-${theme}-${width}.png`)
                await page.locator('[data-testid="printer-card"]').first().screenshot({ path: screenshotPath })
                finding.cardScreenshot = path.relative(path.dirname(output), screenshotPath)
              }
            }
          }
          // At phone width the Jobs page lists jobs as cards, not a table (2.2.0).
          if (row.id === 'A04') finding.assertions.push({ name: 'jobs table ready', pass: await page.getByRole('table').count() > 0
            || (width <= 390 && (await page.locator('[data-testid="job-card"]').count() > 0 || await page.getByText(/No (order |ad-hoc )?jobs found/).count() > 0)) })
          if (row.id === 'A05') finding.assertions.push({ name: 'file input and upload action', pass: await page.locator('input[type=file]').count() > 0 && await page.locator('label[for="file-upload"]').count() > 0 })
          if (row.id === 'A06') finding.assertions.push({ name: 'access groups and quotas ready', pass: await page.getByRole('heading', { name: 'Groups', exact: true }).count() > 0 && await page.getByText(/Print Quotas/i).count() > 0 })
          if (row.id === 'A07') finding.assertions.push({ name: 'backup retention and privacy ready', pass: await page.getByText(/Database Backups/i).count() > 0 && await page.getByText(/Data Retention/i).count() > 0 && await page.getByText(/Privacy & Data/i).count() > 0 })
          if (row.id === 'A09') finding.assertions.push({ name: 'General theme and interface controls ready', pass: await page.getByLabel('Theme family').count() > 0 && await page.getByRole('heading', { name: 'Interface Mode', exact: true }).count() > 0 })
          if (row.id === 'A08') finding.assertions.push({ name: 'education report filters and export ready', pass: await page.getByRole('heading', { name: 'Usage Reports' }).count() > 0 && await page.getByRole('button', { name: /Export CSV/i }).count() > 0 })
          const checkMotion = family === 'fjord' || ['A02', 'A04', 'A06', 'A07'].includes(row.id)
          const metrics = await motionAndTargetMetrics(page, checkMotion, width <= 390)
          finding.motion = { checked: checkMotion, longestMs: metrics.longestMotionMs }
          finding.targetSizes = metrics.targetSizes
          if (checkMotion) finding.assertions.push({ name: 'reduced motion <= 100ms', pass: metrics.longestMotionMs <= 100 })
          finding.assertions.push({ name: 'minimum 24px primary/mobile targets', pass: metrics.targetSizes.below24.length === 0 })
        } catch (error) {
          finding.consoleErrors.push(String(error))
        }
        finding.pass = finding.serious.length === 0 && finding.consoleErrors.length === 0 && finding.unexpected.length === 0 && finding.assertions.every(assertion => assertion.pass)
        if (!finding.pass) {
          const screenshotDir = path.join(path.dirname(output), 'accessibility-screenshots')
          fs.mkdirSync(screenshotDir, { recursive: true })
          const routeSlug = routePath.replaceAll('/', '_') || '_root'
          const screenshotPath = path.join(screenshotDir, `${row.id}-${family}-${routeSlug}-${persona}-${theme}-${width}x${height}.png`)
          await page.screenshot({ path: screenshotPath, fullPage: true })
          finding.screenshot = path.relative(path.dirname(output), screenshotPath)
        }
        results.push(finding)
        await context.close()
      }
    }
  }
  }
}

async function runKeyboardCase(id, route, fixtureName, persona, viewport, scenario) {
  if (selectedRows.size && !selectedRows.has(id)) return
  const context = await browser.newContext({ viewport })
  const page = await context.newPage()
  const finding = { id, route, fixture: fixtureName, persona, theme: 'dark', viewport: `${viewport.width}x${viewport.height}`, axeFindings: [], serious: [], assertions: [], consoleErrors: [], unexpected: [], requests: [] }
  page.on('console', message => { if (message.type() === 'error') finding.consoleErrors.push(message.text()) })
  page.on('pageerror', error => finding.consoleErrors.push(String(error)))
  await preparePage(page, fixtureName, persona, 'dark', finding.unexpected, finding.requests)
  try {
    await page.goto(`${baseURL}${route}`, { waitUntil: 'domcontentloaded' })
    await page.waitForTimeout(250)
    await scenario(page, finding.assertions)
  } catch (error) {
    finding.consoleErrors.push(String(error))
  }
  finding.pass = finding.consoleErrors.length === 0 && finding.unexpected.length === 0 && finding.assertions.length > 0 && finding.assertions.every(assertion => assertion.pass)
  if (!finding.pass) {
    const screenshotDir = path.join(path.dirname(output), 'accessibility-screenshots')
    fs.mkdirSync(screenshotDir, { recursive: true })
    const screenshotPath = path.join(screenshotDir, `${id}-${persona}-${viewport.width}x${viewport.height}.png`)
    await page.screenshot({ path: screenshotPath, fullPage: true })
    finding.screenshot = path.relative(path.dirname(output), screenshotPath)
  }
  results.push(finding)
  await context.close()
}

await runKeyboardCase('K01', '/', 'fleet.json', 'admin', { width: 1440, height: 900 }, async (page, assertions) => {
  await page.keyboard.press('Tab')
  assertions.push({ name: 'skip link is first focus target', pass: await page.evaluate(() => document.activeElement?.textContent?.trim() === 'Skip to content') })
  await page.keyboard.press('Enter')
  assertions.push({ name: 'skip link focuses main content', pass: await page.evaluate(() => document.activeElement?.id === 'main-content') })
})

await runKeyboardCase('K02', '/', 'fleet.json', 'admin', { width: 1440, height: 900 }, async (page, assertions) => {
  const start = page.getByRole('button', { name: /collapse sidebar/i })
  await start.focus()
  const reached = new Set()
  for (let index = 0; index < 30 && reached.size < 3; index += 1) {
    await page.keyboard.press('Tab')
    const item = await page.evaluate(() => {
      const active = document.activeElement
      return active?.closest('nav') && active instanceof HTMLAnchorElement ? active.textContent?.trim() : ''
    })
    if (item) reached.add(item)
  }
  assertions.push({ name: 'sidebar links are reachable in tab order', pass: reached.size >= 3, reached: [...reached] })
})

await runKeyboardCase('K03', '/', 'fleet.json', 'admin', { width: 1440, height: 900 }, async (page, assertions) => {
  const trigger = page.getByRole('button', { name: /collapse sidebar/i })
  await trigger.focus()
  await page.keyboard.press('?')
  const dialog = page.getByRole('dialog', { name: 'Keyboard Shortcuts' })
  await dialog.waitFor()
  assertions.push({ name: 'focus enters shortcut modal', pass: await dialog.evaluate((element) => element.contains(document.activeElement)) })
  const wrapped = await dialog.evaluate((element) => {
    const focusable = [...element.querySelectorAll('button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])')]
    const last = focusable.at(-1)
    if (!(last instanceof HTMLElement)) return false
    last.focus()
    return true
  })
  await page.keyboard.press('Tab')
  assertions.push({ name: 'modal traps forward tab', pass: wrapped && await dialog.evaluate((element) => element.contains(document.activeElement)) })
  await page.keyboard.press('Escape')
  await dialog.waitFor({ state: 'detached' })
  assertions.push({ name: 'escape closes modal and restores focus', pass: await trigger.evaluate((element) => document.activeElement === element) })
})

await runKeyboardCase('K04', '/upload', 'jobs.json', 'operator', { width: 1440, height: 900 }, async (page, assertions) => {
  const input = page.locator('#file-upload')
  await page.locator('body').focus()
  let reached = false
  for (let index = 0; index < 80 && !reached; index += 1) {
    await page.keyboard.press('Tab')
    reached = await input.evaluate((element) => document.activeElement === element)
  }
  assertions.push({ name: 'upload chooser is keyboard reachable', pass: reached })
  assertions.push({ name: 'upload chooser has an accessible label', pass: await input.evaluate((element) => Boolean(element.labels?.[0]?.textContent?.trim())) })
})

await runKeyboardCase('K05', '/settings', 'admin.json', 'admin', { width: 1440, height: 900 }, async (page, assertions) => {
  await page.getByRole('button', { name: 'System', exact: true }).click()
  const trigger = page.getByRole('button', { name: /erase my data/i })
  await trigger.focus()
  await trigger.click()
  const confirmation = page.getByRole('alertdialog', { name: /confirm permanent erasure/i })
  await confirmation.waitFor()
  assertions.push({ name: 'destructive confirmation has alertdialog name and focus', pass: await confirmation.evaluate((element) => element.contains(document.activeElement)) })
  await page.keyboard.press('Escape')
  await confirmation.waitFor({ state: 'detached' })
  assertions.push({ name: 'destructive cancel restores trigger focus', pass: await trigger.evaluate((element) => document.activeElement === element) })
})

await runKeyboardCase('K06', '/', 'fleet.json', 'admin', { width: 1440, height: 900 }, async (page, assertions) => {
  const search = page.locator('#global-search:visible')
  await search.focus()
  await page.keyboard.type('?')
  assertions.push({ name: 'shortcut help does not steal input focus', pass: await search.evaluate((element) => document.activeElement === element && element.value === '?') })
  assertions.push({ name: 'shortcut dialog stays closed while typing', pass: await page.getByRole('dialog', { name: 'Keyboard Shortcuts' }).count() === 0 })
})
await runKeyboardCase('K07', '/timeline', 'timeline.json', 'operator', { width: 375, height: 812 }, async (page, assertions) => {
  const job = page.getByRole('button', { name: /Scheduled bracket/ })
  await job.focus()
  await page.keyboard.press('Enter')
  const dialog = page.getByRole('dialog')
  const move = dialog.getByRole('button', { name: 'Move', exact: true })
  await move.waitFor()
  const hasFocus = el => el === document.activeElement
  assertions.push({ name: 'Job detail opens with focus on Close', pass: await dialog.getByRole('button', { name: 'Close', exact: true }).evaluate(hasFocus) })
  await page.keyboard.press('Tab')
  const reachedMove = await move.evaluate(hasFocus)
  assertions.push({ name: 'Move is keyboard reachable from the drawer close button', pass: reachedMove })
  if (!reachedMove) return
  await page.keyboard.press('Enter')
  const printer = dialog.getByLabel('Printer')
  const start = dialog.getByLabel('Start time')
  const submit = dialog.getByRole('button', { name: 'Move job', disabled: false })
  // Focus enters the drawer while it is sliding in. Measure its open position.
  await dialog.evaluate(async el => {
    await Promise.all(el.getAnimations().map(animation => animation.finished))
  })
  for (const [name, control] of [['Move', move], ['Printer', printer], ['Start time', start], ['Move job', submit]]) {
    const box = await control.boundingBox()
    const detail = box ? `x=${Math.round(box.x)}, y=${Math.round(box.y)}, width=${Math.round(box.width)}, height=${Math.round(box.height)}` : 'no bounding box'
    assertions.push({ name: `${name} fits the screen and has a 44 px target`, detail,
      pass: box && box.width >= 44 && box.height >= 44 && box.x >= 0 && box.x + box.width <= 375 })
  }
  assertions.push({ name: 'Move drawer fits at phone width', pass: await dialog.evaluate(el => el.scrollWidth <= el.clientWidth) })
  await page.keyboard.press('Tab')
  assertions.push({ name: 'Tab reaches Printer', pass: await printer.evaluate(hasFocus) })
  await page.keyboard.press('Tab')
  assertions.push({ name: 'Tab reaches Start time', pass: await start.evaluate(hasFocus) })
  // Chromium tabs through the native date/time segments before leaving the input.
  for (let tab = 0; tab < 10 && await start.evaluate(hasFocus); tab++) await page.keyboard.press('Tab')
  const reachedSubmit = await submit.evaluate(hasFocus)
  assertions.push({ name: 'Tab reaches Move job', pass: reachedSubmit })
  if (!reachedSubmit) return
  await Promise.all([page.waitForResponse(r => r.url().endsWith('/jobs/1/move') && r.request().method() === 'PATCH'), page.keyboard.press('Enter')])
  await dialog.waitFor({ state: 'hidden' })
  assertions.push({ name: 'Move returns focus to the job', pass: await job.evaluate(el => el === document.activeElement) })
})
await browser.close()
fs.mkdirSync(path.dirname(output), { recursive: true })
fs.writeFileSync(output, JSON.stringify({ tool: { axe: '4.10.2', playwright: '1.58.0' }, results }, null, 2) + '\n')
if (results.some(result => !result.pass)) process.exitCode = 1
