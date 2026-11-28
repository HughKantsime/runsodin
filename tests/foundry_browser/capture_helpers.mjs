import { existsSync } from 'node:fs'
import path from 'node:path'
import { evaluatePhoneGate } from './layout_checks.mjs'

// The fixture is spawned in a temporary directory. Keep bare commands on PATH
// and anchor explicit interpreter paths before changing the working directory.
export function fixturePython(command) {
  return path.basename(command) !== command ? path.resolve(command) : command
}

// Playwright normally launches the headless shell. A full-Chromium-only
// installation can run the same captures through the bundled Chromium channel.
export async function launchCaptureBrowser(chromium) {
  try {
    return await chromium.launch({ headless: true })
  } catch (error) {
    if (!error.message.includes("Executable doesn't exist") || !existsSync(chromium.executablePath())) throw error
    return chromium.launch({ headless: true, channel: 'chromium' })
  }
}

export async function captureCompact(page, capture) {
  const compact = page.getByRole('button', { name: 'Compact', exact: true })
  if (!await compact.isVisible()) return
  await compact.click()
  await capture()
  await page.getByRole('button', { name: 'Comfortable', exact: true }).click()
}

export function classicCaptures(screenshots, widths) {
  return screenshots.filter(s => s.theme === 'classic' && !s.extra && widths.includes(s.width))
}

export function recordPhoneGate(report, allowlist, phoneFail) {
  const gate = evaluatePhoneGate(report.phoneLayout, allowlist, { phoneFail })
  report.phoneLayout = gate.entries
  report.phoneAllowlisted = gate.allowlisted
  report.phoneStaleAllowlist = gate.stale
  report.phoneSummary = gate.summary
  for (const failure of gate.failures) console.error(failure)
  report.failures.push(...gate.failures)
}
