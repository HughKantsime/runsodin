import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { inspectFoundryLayout, collectPhoneLayout, documentOverflow, clippedRight, overlapsBottomNav, activeTabHidden, smallTapTargets, judgePhoneLayout, phoneFindingCount, phoneFindingSummary, summarizePhoneLayout, resolvePhoneGateOptions, validatePhoneAllowlist, applyPhoneAllowlist, formatPhoneFailure, evaluatePhoneGate } from './layout_checks.mjs'
const require = createRequire(new URL('../../frontend/package.json', import.meta.url))
const { JSDOM } = require('jsdom')
function fixture(html, width = 390) {
  const dom = new JSDOM(`<div data-foundry-page="/">${html}</div>`, { runScripts: 'outside-only' })
  const { window } = dom
  window.Range.prototype.getClientRects = () => [{ top: 0, width: 40, height: 15 }]
  window.innerWidth = width
  Object.defineProperty(window.document.documentElement, 'scrollWidth', { value: width })
  window.HTMLElement.prototype.checkVisibility = function () { return !this.hidden }
  window.HTMLElement.prototype.getBoundingClientRect = function () {
    const left = Number(this.dataset.left || 0), width = Number(this.dataset.width || 44), height = Number(this.dataset.height || 44)
    return { left, right: left + width, top: 0, bottom: height, width, height }
  }
  for (const el of window.document.querySelectorAll('*')) el.style.fontSize = '15px'
  const check = () => window.eval(`(${inspectFoundryLayout.toString()})()`)
  return { window, check, close: () => dom.window.close() }
}
test('finds clipped banner actions and camera chips even with no document overflow', () => {
  const f = fixture('<article style="overflow:hidden"><button data-left="360" data-width="90">Resume</button><span data-left="20" data-width="420">Unavailable</span></article>')
  const result = f.check()
  assert.equal(result.overflow, false)
  assert.equal(result.rightOverflow.length, 2)
  f.close()
})
test('text inside a scaled drawing is judged at the size it is drawn on screen', () => {
  const f = fixture('<span id="up">Scaled up</span><span id="down">Scaled down</span><span id="turned">Turned</span><span id="none">No matrix</span><span id="plain">Plain</span>')
  const set = (id, size, matrix) => {
    const el = f.window.document.getElementById(id)
    el.style.fontSize = size
    if (matrix !== undefined) el.getScreenCTM = () => matrix
  }
  set('up', '8px', { a: 2, b: 0, c: 0, d: 2 }) // drawn at 16 px
  set('down', '20px', { a: .5, b: 0, c: 0, d: .5 }) // drawn at 10 px
  set('turned', '10px', { a: 0, b: 1.5, c: -1.5, d: 0 }) // a quarter turn, drawn at 15 px
  set('none', '12px', null) // no matrix: the computed size counts
  set('plain', '12px')
  assert.deepEqual([...f.check().smallText], ['span Scaled down', 'span No matrix', 'span Plain'])
  f.close()
})
test('allows actual content inside an in-viewport horizontal scroller', () => {
  const f = fixture('<div id="scroll" style="overflow-x:auto" data-width="350"><table data-width="920"><tbody><tr><td data-left="900">Job</td></tr></tbody></table></div>')
  const scroller = f.window.document.getElementById('scroll')
  Object.defineProperties(scroller, { clientWidth: { value: 350 }, scrollWidth: { value: 944 }, clientLeft: { value: 0 } })
  assert.equal(f.check().rightOverflow.length, 0)
  f.close()
})
test('does not exempt a scroller or its children when the scroller itself overflows', () => {
  const f = fixture('<div id="scroll" style="overflow-x:auto" data-width="450"><button data-left="400">Action</button></div>')
  Object.defineProperties(f.window.document.getElementById('scroll'), { clientWidth: { value: 450 }, scrollWidth: { value: 800 } })
  assert.equal(f.check().rightOverflow.length, 2)
  f.close()
})
test('overflow hidden is not a scroll exemption, hidden elements are ignored', () => {
  const f = fixture('<span hidden data-width="500">Hidden</span><div style="overflow-x:hidden"><span data-width="500">Clipped</span></div>')
  assert.equal(f.check().rightOverflow.length, 1)
  f.close()
})
test('skips inert, aria-hidden and visibility-hidden subtrees but still checks an open drawer', () => {
  const f = fixture(`<div inert data-left="390"><button data-left="400">Closed inert drawer</button></div>
    <div aria-hidden="true" data-left="390"><button data-left="400">Closed aria drawer</button></div>
    <div style="visibility:hidden" data-left="390"><button style="visibility:visible" data-left="400">Hidden ancestor</button></div>
    <div aria-hidden="false"><button data-left="400">Open drawer</button></div>`)
  const result = f.check()
  assert.equal(result.rightOverflow.length, 1)
  assert.equal(result.rightOverflow[0].element, 'button Open drawer')
  f.close()
})
test('18px native checkboxes pass with a 44px label but fail with a small label', () => {
  const f = fixture('<label><input type="checkbox" data-width="18" data-height="18" /></label><label data-width="20" data-height="20"><input type="checkbox" data-width="18" data-height="18" /></label>')
  assert.equal(f.check().smallTargets.length, 1)
  f.close()
})
test('checks narrow widths including 768, leaves the desktop overflow check unchanged', () => {
  for (const width of [390, 768, 1440]) {
    const f = fixture(`<span data-left="${width}" data-width="100">Overflow</span>`, width)
    assert.equal(f.check().rightOverflow.length, width <= 768 ? 1 : 0)
    f.close()
  }
})
test('flags a single-word pill split across lines, skips multi-word controls', () => {
  const f = fixture('<span class="foundry-status">Queued</span><button>Two words</button>')
  f.window.Range.prototype.getClientRects = () => [{ top: 0, width: 25, height: 15 }, { top: 15, width: 10, height: 15 }]
  assert.equal(f.check().wrappedWords.length, 1)
  f.close()
})
test('a single line and fractional duplicate range rectangles do not flag wrapping', () => {
  const f = fixture('<span class="foundry-status">Queued</span>')
  f.window.Range.prototype.getClientRects = () => [{ top: 0.1, width: 25, height: 15 }, { top: 0.2, width: 10, height: 15 }]
  assert.equal(f.check().wrappedWords.length, 0)
  f.close()
})
test('flags split headings and table codes at both phone and tablet widths', () => {
  for (const width of [390, 768, 1440]) {
    const f = fixture('<h1>Orders</h1><h2>Stock</h2><h3>Spools</h3><table><thead><tr><th>Material</th></tr></thead><tbody><tr><td>508BCA</td><td>2010g</td></tr></tbody></table>', width)
    f.window.Range.prototype.getClientRects = () => [{ top: 0, width: 25, height: 15 }, { top: 15, width: 10, height: 15 }]
    assert.deepEqual(Array.from(f.check().wrappedWords), width <= 768
      ? ['h1 Orders', 'h2 Stock', 'h3 Spools', 'th Material', 'td 508BCA', 'td 2010g'] : [])
    f.close()
  }
})
test('word checks skip spaces, mixed markup, multiple text nodes and hidden headings or cells', () => {
  const f = fixture('<h1>Print Log</h1><h2>Two\nwords</h2><h3><span>Stock</span></h3><h1 id="split">Order</h1><h2>Stock<!-- comment --></h2><h1 hidden>Orders</h1><table><tbody><tr><td>0 rolls / 0 g</td><td><span>508BCA</span></td><td hidden>508BCA</td><td> </td></tr></tbody></table>')
  f.window.document.getElementById('split').appendChild(f.window.document.createTextNode('s'))
  f.window.Range.prototype.getClientRects = () => [{ top: 0, width: 25, height: 15 }, { top: 15, width: 10, height: 15 }]
  assert.equal(f.check().wrappedWords.length, 0)
  f.close()
})
test('single-line headings and cells do not flag wrapping', () => {
  const f = fixture('<h1>Orders</h1><h2>Stock</h2><h3>Spools</h3><table><thead><tr><th>Material</th></tr></thead><tbody><tr><td>508BCA</td></tr></tbody></table>')
  assert.equal(f.check().wrappedWords.length, 0)
  f.close()
})

// ---- phone-width checks: judging functions take plain objects, no browser ----
const rect = (left, top, width, height) => ({ left, top, width, height, right: left + width, bottom: top + height })
const baseData = (over = {}) => ({ viewport: { width: 390, height: 900 }, scrollWidth: 390, nav: null, elements: [], strips: [], targets: [], ...over })

test('documentOverflow: only when scrollWidth exceeds viewport + 1', () => {
  assert.equal(documentOverflow(baseData({ scrollWidth: 391 })), false)
  assert.equal(documentOverflow(baseData({ scrollWidth: 392 })), true)
})
test('clippedRight: flags elements past the right edge unless inside a scroller', () => {
  const data = baseData({ elements: [
    { label: 'button Resume', position: 'static', rect: rect(360, 0, 90, 44), inScroller: false },
    { label: 'td Job', position: 'static', rect: rect(900, 0, 40, 20), inScroller: true },
    { label: 'span edge', position: 'static', rect: rect(350, 0, 41, 20), inScroller: false },
  ] })
  const found = clippedRight(data)
  assert.equal(found.length, 1)
  assert.equal(found[0].element, 'button Resume')
  assert.equal(found[0].right, 450)
})
test('overlapsBottomNav: fixed/sticky overlap only; nav, its descendants and touching edges are ignored', () => {
  const nav = rect(0, 844, 390, 56)
  const data = baseData({ nav, elements: [
    { label: 'nav', position: 'fixed', rect: nav, isNav: true, inNav: false },
    { label: 'a Home', position: 'static', rect: rect(0, 844, 78, 56), inNav: true },
    { label: 'div pill', position: 'fixed', rect: rect(100, 820, 120, 40), isNav: false, inNav: false },
    { label: 'div header', position: 'sticky', rect: rect(0, 0, 390, 60), isNav: false, inNav: false },
    { label: 'div touching', position: 'fixed', rect: rect(0, 800, 100, 44), isNav: false, inNav: false },
    { label: 'div static', position: 'static', rect: rect(0, 830, 100, 44), isNav: false, inNav: false },
  ] })
  const found = overlapsBottomNav(data)
  assert.equal(found.length, 1)
  assert.equal(found[0].element, 'div pill')
  assert.equal(found[0].height, 16)
  assert.equal(overlapsBottomNav(baseData()).length, 0)
})
test('activeTabHidden: active tab must be fully inside the strip', () => {
  const strip = rect(0, 100, 390, 44)
  const data = baseData({ strips: [
    { label: 'div strip', rect: strip, actives: [{ label: 'button Jobs', rect: rect(10, 100, 80, 44) }] },
    { label: 'div strip2', rect: strip, actives: [{ label: 'button Spools', rect: rect(340, 100, 80, 44) }] },
    { label: 'div strip3', rect: strip, actives: [{ label: 'button Left', rect: rect(-30, 100, 80, 44) }] },
  ] })
  assert.deepEqual(activeTabHidden(data).map(f => f.tab), ['button Spools', 'button Left'])
})
test('overlapsBottomNav ignores an empty click-through layer and sticky content that is not pinned to the bottom', () => {
  const nav = rect(0, 844, 390, 56)
  const over = rect(16, 16, 358, 868)
  const data = baseData({ nav, elements: [
    { label: 'div toast host', position: 'fixed', rect: over, inScroller: false, isNav: false, inNav: false, ignorable: true },
    { label: 'div real bar', position: 'fixed', rect: over, inScroller: false, isNav: false, inNav: false, ignorable: false },
  ] })
  assert.deepEqual(overlapsBottomNav(data).map(o => o.element), ['div real bar'])
})
test('smallTapTargets: evaluates every target under 44 in either dimension, with 20 sample targets per capture', () => {
  const targets = [
    { label: 'a ok', area: 'nav', rect: rect(0, 0, 44, 44) },
    { label: 'button narrow', area: 'nav', rect: rect(0, 0, 43, 56) },
    { label: 'button short', area: 'action', rect: rect(0, 0, 80, 32) },
  ]
  const found = smallTapTargets(baseData({ targets }))
  assert.deepEqual(found.map(t => t.element), ['button narrow', 'button short'])
  assert.equal(found[1].height, 32)
  const many = Array.from({ length: 30 }, (_, i) => ({ label: `button ${i}`, area: 'action', rect: rect(0, 0, 20, 20) }))
  const findings = judgePhoneLayout(baseData({ targets: many }))
  assert.equal(findings.smallTapTargets.length, 30)
  const gate = evaluatePhoneGate([phoneCapture(findings)])
  assert.equal(gate.entries[0].count, 30)
  assert.equal(gate.entries[0].smallTapTargets.length, 20)
  assert.equal(gate.summary.byTheme.classic.smallTapTargets, 30)
  assert.match(gate.failures[0], /button 29 \(20x20\)/)
})
test('judgePhoneLayout, counts, summaries and overlay mode', () => {
  const nav = rect(0, 844, 390, 56)
  const data = baseData({ scrollWidth: 500, nav,
    elements: [{ label: 'div pill', position: 'fixed', rect: rect(100, 820, 120, 40), inScroller: false, isNav: false, inNav: false }],
    strips: [{ label: 's', rect: rect(0, 0, 390, 44), actives: [{ label: 't', rect: rect(380, 0, 80, 44) }] }],
    targets: [{ label: 'b', area: 'action', rect: rect(0, 0, 20, 20) }] })
  const full = judgePhoneLayout(data)
  assert.equal(full.documentOverflow, true)
  assert.equal(phoneFindingCount(full), 4)   // overflow, nav overlap, hidden tab, small target; nothing is clipped
  assert.match(phoneFindingSummary(full), /documentOverflow: 1, clippedRight: 0|documentOverflow: 1/)
  const overlay = judgePhoneLayout(data, { overlay: true })
  assert.equal(overlay.overlapsBottomNav.length, 0)
  assert.equal(overlay.activeTabHidden.length, 0)
  const summary = summarizePhoneLayout([{ theme: 'classic', ...full }, { theme: 'foundry', ...judgePhoneLayout(baseData()) }])
  assert.equal(summary.captures, 2)
  assert.equal(summary.withFindings, 1)
  assert.equal(summary.byTheme.classic.smallTapTargets, 1)
  assert.equal(summary.byTheme.foundry.documentOverflow, 0)
})
test('collectPhoneLayout gathers rectangles and flags without judging', () => {
  const f = fixture(`<nav style="position:fixed" data-width="390" data-height="56"><button data-width="78" data-height="56">Home</button></nav>
    <div style="position:fixed" data-width="120" data-height="40">Banner</div>
    <span data-left="380" data-width="50">Wide</span>`)
  f.window.innerHeight = 56
  const data = f.window.eval(`(${collectPhoneLayout.toString()})()`)
  assert.ok(data.nav)
  assert.equal(data.viewport.width, 390)
  const byLabel = label => Array.from(data.elements).find(e => e.label.includes(label))
  assert.equal(byLabel('nav').isNav, true)
  assert.equal(byLabel('Banner').position, 'fixed')
  assert.equal(byLabel('Wide').inScroller, false)
  assert.equal(Array.from(data.targets).filter(t => t.area === 'nav').length, 1)
  f.close()
})

// ---- phone-layout gate: fail-by-default, allowlist matching, stale entries, report-only ----
const phoneCapture = (over = {}) => ({
  route: '/settings?tab=notifications',
  theme: 'classic',
  width: 390,
  filename: 'classic-390-settings-notifications.png',
  documentOverflow: false,
  clippedRight: [],
  overlapsBottomNav: [],
  activeTabHidden: [],
  smallTapTargets: [],
  count: 0,
  ...over,
})

test('resolvePhoneGateOptions: fails by default, supports --phone-report-only and --widths', () => {
  const defaults = resolvePhoneGateOptions([], {})
  assert.equal(defaults.phoneFail, true)
  assert.equal(defaults.reportOnly, false)
  assert.deepEqual(defaults.widths, [1440, 768, 390])
  assert.equal(resolvePhoneGateOptions(['--phone-report-only'], {}).phoneFail, false)
  assert.equal(resolvePhoneGateOptions([], { ODIN_FOUNDRY_PHONE_REPORT_ONLY: '1' }).phoneFail, false)
  assert.equal(resolvePhoneGateOptions([], { ODIN_FOUNDRY_PHONE_FAIL: '0' }).phoneFail, false)
  assert.equal(resolvePhoneGateOptions(['--phone-fail'], {}).phoneFail, true)
  assert.deepEqual(resolvePhoneGateOptions(['--widths=390'], {}).widths, [390])
  assert.deepEqual(resolvePhoneGateOptions(['--width=390,768,390'], {}).widths, [390, 768])
  assert.throws(() => resolvePhoneGateOptions(['--widths=0'], {}), /Invalid viewport width/)
  assert.throws(() => resolvePhoneGateOptions(['--widths=abc'], {}), /Invalid viewport width/)
})

test('validatePhoneAllowlist: enforces required fields and checked-in allowlist is valid', () => {
  const checkedIn = JSON.parse(readFileSync(new URL('./phone-allowlist.json', import.meta.url), 'utf8'))
  assert.deepEqual(validatePhoneAllowlist(checkedIn), checkedIn)
  assert.throws(() => validatePhoneAllowlist({}), /JSON array/)
  assert.throws(() => validatePhoneAllowlist([{ route: '/x', element: 'button "Show"', date: '2026-11-28' }]), /"reason"/)
  assert.throws(() => validatePhoneAllowlist([{ route: '/x', element: 'button "Show"', reason: 'why', date: '2026-11-28', check: 'bogus' }]), /unknown check/)
  assert.throws(() => validatePhoneAllowlist([{ route: '/x', element: 'button "Show"', reason: 'why', date: '2026-11-28', theme: 'bogus' }]), /unknown theme/)
})

test('allowlist matching suppresses listed findings and leaves unlisted ones failing with route, element and size', () => {
  const target = { element: 'button.field-action "Show"', area: 'action', width: 32, height: 16 }
  const extra = { element: 'button "Tiny"', area: 'action', width: 28, height: 24 }
  const allowlist = [{ route: '/settings?tab=notifications', element: 'button.field-action "Show"', reason: 'temporary test exception', date: '2026-11-28' }]

  const clean = evaluatePhoneGate([phoneCapture({ smallTapTargets: [target], count: 1 })], allowlist)
  assert.equal(clean.failures.length, 0)
  assert.equal(clean.allowlisted.length, 1)
  assert.equal(clean.stale.length, 0)
  assert.equal(clean.summary.withFindings, 0)
  assert.equal(clean.summary.allowlisted, 1)

  const partial = evaluatePhoneGate([phoneCapture({ smallTapTargets: [target, extra], count: 2 })], allowlist)
  assert.equal(partial.failures.length, 1)
  assert.match(partial.failures[0], /\/settings\?tab=notifications/)
  assert.match(partial.failures[0], /button "Tiny" \(28x24\)/)
  assert.doesNotMatch(partial.failures[0], /button\.field-action "Show"/)
  assert.equal(formatPhoneFailure(partial.entries[0]), partial.failures[0])
})

test('stale allowlist entry fails the run when no finding matches it', () => {
  const allowlist = [{ route: '/settings?tab=notifications', element: 'button "Show"', reason: 'fixed now', date: '2026-11-28' }]
  const result = evaluatePhoneGate([phoneCapture()], allowlist)
  assert.equal(result.stale.length, 1)
  assert.equal(result.failures.length, 1)
  assert.match(result.failures[0], /stale allowlist entry/)
  assert.match(result.failures[0], /\/settings\?tab=notifications/)
  assert.match(result.failures[0], /button "Show"/)
  assert.equal(result.summary.staleAllowlist, 1)

  // No phone captures run (e.g., --widths=1440,768): do not flag stale allowlist entries.
  const noPhoneRun = evaluatePhoneGate([], allowlist)
  assert.equal(noPhoneRun.stale.length, 0)
  assert.equal(noPhoneRun.failures.length, 0)
})

test('report-only mode records findings and stale allowlist entries without failing', () => {
  const finding = { element: 'button "Show"', area: 'action', width: 32, height: 16 }
  const staleRule = [{ route: '/jobs', element: 'button "Old"', reason: 'no longer small', date: '2026-11-28' }]
  const result = evaluatePhoneGate([phoneCapture({ smallTapTargets: [finding], count: 1 })], staleRule, { phoneFail: false })
  assert.equal(result.failures.length, 0)
  assert.equal(result.summary.failOnFindings, false)
  assert.equal(result.summary.withFindings, 1)
  assert.equal(result.summary.staleAllowlist, 1)
  assert.equal(applyPhoneAllowlist([phoneCapture()], staleRule).stale.length, 1)
})

test('the twenty-first small target fails after twenty allowed targets', () => {
  const targets = Array.from({ length: 21 }, (_, i) => ({ label: `button ${i}`, area: 'action', rect: rect(0, 0, 28, 24) }))
  const capture = phoneCapture(judgePhoneLayout(baseData({ targets })))
  const rules = targets.slice(0, 20).map(t => ({ route: capture.route, element: t.label, reason: 'test', date: '2026-11-28' }))
  const gate = evaluatePhoneGate([capture], rules)
  assert.equal(gate.allowlisted.length, 20)
  assert.equal(gate.stale.length, 0)
  assert.equal(gate.failures.length, 1)
  assert.match(gate.failures[0], /button 20 \(28x24\)/)
  assert.equal(gate.summary.byTheme.classic.smallTapTargets, 1)
})

test('a Fjord exception only matches the Fjord capture', () => {
  const target = { element: 'Show', area: 'action', width: 30, height: 32 }
  const classic = phoneCapture({ smallTapTargets: [target] })
  const fjord = { ...classic, theme: 'fjord', filename: 'fjord-390.png' }
  const rule = { theme: 'fjord', route: fjord.route, element: 'Show', reason: 'test', date: '2026-11-28' }
  const result = evaluatePhoneGate([classic, fjord], [rule])
  assert.deepEqual(result.allowlisted.map(f => f.theme), ['fjord'])
  assert.deepEqual(result.failures, [formatPhoneFailure(classic)])
})

test('a small row action after 500 full-size controls still reaches the gate', () => {
  const f = fixture('<article>' + '<button>OK</button>'.repeat(500) + '<button data-width="18">Last</button></article>')
  try {
    const data = f.window.eval(`(${collectPhoneLayout.toString()})()`)
    assert.equal(data.targets.length, 501)
    assert.match(evaluatePhoneGate([phoneCapture(judgePhoneLayout(data))]).failures[0], /Last.*18x44/)
  } finally { f.close() }
})
