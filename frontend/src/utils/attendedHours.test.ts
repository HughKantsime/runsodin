import { describe, expect, it } from 'vitest'
import type { Printer, PrintJob } from '../types'
import { formatExpectedFinish, printersDoneBefore, unattendedRanges } from './attendedHours'

describe('attendedHours utilities', () => {
  it('formats unattended finish line with local day and next staffed time', () => {
    const line = formatExpectedFinish({
      status: 'scheduled',
      scheduled_end: '2026-10-13T03:10:00Z',
      finish_attended: false,
      ready_at: '2026-10-13T05:00:00Z',
    })
    expect(line).toMatch(/^Finishes .+ · nobody there until /)
  })

  it('returns null when attended hours are off', () => {
    expect(
      formatExpectedFinish({
        status: 'scheduled',
        scheduled_end: '2026-10-13T03:10:00Z',
        finish_attended: null,
        ready_at: '2026-10-13T03:10:00Z',
      }),
    ).toBeNull()
  })

  it('computes complement unattended bands within a range', () => {
    const start = Date.parse('2026-10-12T00:00:00Z')
    const end = Date.parse('2026-10-12T24:00:00Z')
    const gaps = unattendedRanges(start, end, [
      { start: '2026-10-12T09:00:00Z', end: '2026-10-12T17:00:00Z' },
    ])
    expect(gaps).toEqual([
      { startMs: Date.parse('2026-10-12T00:00:00Z'), endMs: Date.parse('2026-10-12T09:00:00Z') },
      { startMs: Date.parse('2026-10-12T17:00:00Z'), endMs: Date.parse('2026-10-12T24:00:00Z') },
    ])
  })

  it('lists printers finishing before the current or next attended window ends', () => {
    const now = Date.parse('2026-10-12T12:00:00Z')
    const windowEnd = Date.parse('2026-10-12T17:00:00Z')
    const printers = [
      { id: 1, name: 'P1S-A', gcode_state: 'RUNNING', is_active: true } as Printer,
      { id: 2, name: 'P1S-B', gcode_state: 'RUNNING', is_active: true } as Printer,
      { id: 3, name: 'X1C-C', gcode_state: 'IDLE', is_active: true } as Printer,
    ]
    const prints = [
      { id: 10, printer_id: 1, status: 'running', remaining_minutes: 90, display_name: 'Bracket' } as PrintJob,
      { id: 11, printer_id: 2, status: 'running', remaining_minutes: 400, display_name: 'Big case' } as PrintJob,
    ]
    const result = printersDoneBefore(windowEnd, printers, prints, now)
    expect(result.map(r => r.printer.id)).toEqual([1])
  })
})
