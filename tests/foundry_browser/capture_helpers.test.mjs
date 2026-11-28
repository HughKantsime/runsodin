import { test } from 'node:test'
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import path from 'node:path'
import { captureViewports, resolvePhoneGateOptions } from './layout_checks.mjs'
import { fixturePython, launchCaptureBrowser, captureCompact, classicCaptures, recordPhoneGate } from './capture_helpers.mjs'

test('Fjord joins phone captures while desktop and Classic-only keep their theme sets', () => {
  const classic = [{ theme: 'classic', width: 768 }, { theme: 'classic', width: 390 }]
  assert.deepEqual([...captureViewports([768, 390], true)], classic)
  assert.deepEqual([...captureViewports([768, 390], false)], [
    ...classic, { theme: 'foundry', width: 768 }, { theme: 'foundry', width: 390 }, { theme: 'fjord', width: 390 },
  ])
})

test('the Make gate forces failure despite inherited report-only settings', () => {
  const recipe = execFileSync('make', ['-n', 'test-phone-layout'], { cwd: new URL('../../', import.meta.url), encoding: 'utf8' })
  const invocation = recipe.split('\n').find(line => line.includes('screenshots.mjs') && line.includes('--widths='))
  const options = resolvePhoneGateOptions(invocation.trim().split(/\s+/), {
    ODIN_FOUNDRY_PHONE_REPORT_ONLY: '1', ODIN_FOUNDRY_PHONE_FAIL: '0',
  })
  assert.equal(options.phoneFail, true)
  assert.deepEqual(options.widths, [390])
})

test('a relative fixture interpreter stays anchored and a bare command still uses PATH', () => {
  const relative = '.venv/bin/python'
  const absolute = path.join(process.cwd(), relative)
  assert.equal(fixturePython(relative), absolute)
  assert.equal(fixturePython(absolute), absolute)
  assert.equal(fixturePython('python3'), 'python3')
})

test('browser preflight and capture can launch with only the headless shell installed', async () => {
  const browser = {}
  const chromium = {
    executablePath: () => assert.fail('full Chromium is not installed'),
    launch: async options => { assert.deepEqual(options, { headless: true }); return browser },
  }
  assert.equal(await launchCaptureBrowser(chromium), browser)
})

test('a missing shell falls back to installed full Chromium, other launch failures propagate', async () => {
  const browser = {}
  const chromium = {
    executablePath: () => process.execPath,
    launch: async ({ channel }) => {
      if (!channel) throw new Error("Executable doesn't exist at headless-shell")
      assert.equal(channel, 'chromium')
      return browser
    },
  }
  assert.equal(await launchCaptureBrowser(chromium), browser)
  chromium.launch = async () => { throw new Error('permission denied') }
  await assert.rejects(launchCaptureBrowser(chromium), /permission denied/)
})

test('a failed gate prints the route, label and measurements; report-only is quiet', t => {
  const stderr = t.mock.method(console, 'error', () => {})
  for (const phoneFail of [false, true]) {
    const report = { failures: [], phoneLayout: [{
      route: '/jobs', filename: 'fjord-390-jobs.png', theme: 'fjord',
      documentOverflow: false, clippedRight: [], overlapsBottomNav: [], activeTabHidden: [],
      smallTapTargets: [{ element: 'Retry job', width: 30, height: 20 }],
    }] }
    recordPhoneGate(report, [], phoneFail)
    assert.equal(report.failures.length, Number(phoneFail))
    assert.deepEqual(stderr.mock.calls.map(call => call.arguments[0]), report.failures)
  }
  assert.match(stderr.mock.calls[0].arguments[0], /\/jobs.*Retry job \(30x20\)/)
})

test('compact capture skips a hidden density control and restores Comfortable when visible', async () => {
  for (const visible of [false, true]) {
    const actions = []
    const page = { getByRole: (_, { name }) => ({ isVisible: async () => visible, click: async () => actions.push(name) }) }
    await captureCompact(page, () => actions.push('capture'))
    assert.deepEqual(actions, visible ? ['Compact', 'capture', 'Comfortable'] : [])
  }
})

test('desktop baseline selection keeps requested scroll captures and excludes phone references', () => {
  const reference = [
    { theme: 'classic', width: 1440 }, { theme: 'classic', width: 768, scrollPart: 1 },
    { theme: 'classic', width: 390 }, { theme: 'classic', width: 768, extra: true },
    { theme: 'foundry', width: 1440 },
  ]
  assert.deepEqual(classicCaptures(reference, [1440, 768]), reference.slice(0, 2))
})
