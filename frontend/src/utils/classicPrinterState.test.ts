import { expect, it } from 'vitest'
import { classicPrinterState } from './classicPrinterState'

const fault = { hms_errors: [{ severity: 'error', code: 'HMS-1' }] }

it.each([
  [{ gcode_state: 'PAUSE', last_seen: null, ...fault }, 'offline'],
  [{ display_state: 'offline', gcode_state: 'RUNNING', ...fault }, 'offline'],
  [{ display_state: 'needs_attention', gcode_state: 'PAUSE' }, 'error'],
  [{ display_state: 'needs_attention', ...fault }, 'error'],
  [{ gcode_state: 'PAUSE', ...fault }, 'paused'],
  [{ gcode_state: 'PAUSED' }, 'paused'],
  [{ gcode_state: 'ONPAUSE' }, 'paused'],
  [{ display_state: 'paused', gcode_state: 'RUNNING' }, 'paused'],
  [{ gcode_state: 'RUNNING', ...fault }, 'error'],
  [{ gcode_state: 'PRINTING', hms_errors: [{ severity: 'info' }] }, 'printing'],
  [{ gcode_state: 'IDLE' }, 'idle'],
] as const)('maps %j to %s', (report, expected) => {
  expect(classicPrinterState({ last_seen: new Date().toISOString(), ...report })).toBe(expected)
})

it.each(['idle', 'online', 'active'] as const)('keeps the caller’s %s fallback', fallback => {
  expect(classicPrinterState({ last_seen: new Date().toISOString(), gcode_state: 'IDLE' }, fallback)).toBe(fallback)
})
