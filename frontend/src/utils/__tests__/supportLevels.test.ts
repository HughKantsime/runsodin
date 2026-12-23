import { afterEach, expect, it } from 'vitest'
import { SUPPORT_LEVELS, PRINTER_TYPE_OPTIONS, experimentalWarning, isMonitorOnlyType, printerTypeLabel, supportLevelOfPrinter, supportLevelOfType } from '../supportLevels'

const original = { ...SUPPORT_LEVELS }
afterEach(() => { for (const key of Object.keys(SUPPORT_LEVELS)) delete SUPPORT_LEVELS[key]; Object.assign(SUPPORT_LEVELS, original) })

it('maps current types, manual printers and unknown types', () => {
  expect(supportLevelOfType('bambu')).toBe('supported')
  expect(supportLevelOfType(' Moonraker ')).toBe('supported')
  expect(supportLevelOfType(null)).toBeNull()
  expect(supportLevelOfType('made_up')).toBe('unsupported')
})

it('prefers the level the server reports', () => {
  expect(supportLevelOfPrinter({ api_type: 'bambu', support_level: 'experimental' })).toBe('experimental')
  expect(supportLevelOfPrinter({ api_type: 'bambu', support_level: 'bogus' })).toBe('supported')
})

it('labels an Experimental type in the add-printer list (table marked in the test only)', () => {
  const moonraker = PRINTER_TYPE_OPTIONS.find(o => o.value === 'moonraker')!
  expect(printerTypeLabel(moonraker)).toBe('Klipper / Moonraker')
  SUPPORT_LEVELS.moonraker = 'experimental'
  expect(printerTypeLabel(moonraker)).toBe('Klipper / Moonraker — Experimental')
})

it('lists OctoPrint as an enabled Experimental option', () => {
  const octoprint = PRINTER_TYPE_OPTIONS.find(o => o.value === 'octoprint')!
  expect(octoprint.disabled).toBeUndefined()
  expect(supportLevelOfType('octoprint')).toBe('experimental')
  expect(printerTypeLabel(octoprint)).toBe('OctoPrint — Experimental')
})

it('lists Ultimaker as an enabled, monitoring-only Experimental option', () => {
  const ultimaker = PRINTER_TYPE_OPTIONS.find(o => o.value === 'ultimaker')!
  expect(ultimaker.disabled).toBeUndefined()
  expect(supportLevelOfType('ultimaker')).toBe('experimental')
  expect(printerTypeLabel(ultimaker)).toBe('Ultimaker — Experimental')
  expect(isMonitorOnlyType(' Ultimaker ')).toBe(true)
  expect(isMonitorOnlyType('octoprint')).toBe(false)
  expect(experimentalWarning('ultimaker')).toMatch(/not available for this printer type yet/)
})

it('uses the spec warning for OctoPrint and a generic one otherwise', () => {
  expect(experimentalWarning('octoprint')).toBe("Built from OctoPrint's public API and not yet verified on real hardware. Sending jobs and controls may not work as expected. Send printer diagnostics if something is wrong.")
  expect(experimentalWarning('other')).toMatch(/^Built from public documentation and not yet verified on real hardware\./)
})

it('labels CC2 Experimental and distinguishes it from Elegoo SDCP', () => {
  const option = PRINTER_TYPE_OPTIONS.find(o => o.value === 'elegoo_cc2')!
  expect(supportLevelOfType(option.value)).toBe('experimental')
  expect(printerTypeLabel(option)).toBe('Elegoo Centauri Carbon 2 (Experimental)')
  expect(isMonitorOnlyType(option.value)).toBe(false)
  expect(supportLevelOfType('elegoo')).toBe('supported')
})

it('offers Raise3D as Experimental and monitoring only', () => {
  const option = PRINTER_TYPE_OPTIONS.find(o => o.value === 'raise3d')!
  expect(option.disabled).toBeUndefined()
  expect(printerTypeLabel(option)).toBe('Raise3D (Remote Access API) — Experimental')
  expect(supportLevelOfType('raise3d')).toBe('experimental')
  expect(isMonitorOnlyType(' Raise3D ')).toBe(true)
  expect(experimentalWarning('raise3d')).toMatch(/two open-source clients.*not yet verified.*Monitoring only/)
})
