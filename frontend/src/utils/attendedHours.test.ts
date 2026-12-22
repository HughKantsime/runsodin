import { describe, expect, it } from 'vitest'
import type { Printer, PrintJob } from '../types'
import { formatExpectedFinish, printersDoneBefore, timelineBands, unattendedRanges } from './attendedHours'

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

  it('shades each instant once when attendance gaps and a printer closure overlap', () => {
    const start = Date.parse('2026-12-21T00:00:00Z'), end = Date.parse('2026-12-23T00:00:00Z'), hour = 3600000
    const bands = timelineBands({
      attended_hours_enabled: true,
      attended_windows: [
        { start: '2026-12-21T09:00:00Z', end: '2026-12-21T17:00:00Z' },
        { start: '2026-12-22T09:00:00Z', end: '2026-12-22T17:00:00Z' },
      ],
      // Listed after the attendance windows although it begins between them.
      unavailable: [{ printer_id: 4, starts_at: '2026-12-21T18:00:00Z', ends_at: '2026-12-22T08:00:00Z' }],
    } as never, start, end, (end - start) / hour)(4)
    const round = (value: number) => Math.round(value * 1000) / 1000
    const spans = bands.map(band => [band.kind, round(band.left), round(band.left + band.width)]).sort((a, b) => Number(a[1]) - Number(b[1]))
    expect(spans).toEqual([
      ['unattended', 0, 9], ['unattended', 17, 18], ['unavailable', 18, 32], ['unattended', 32, 33], ['unattended', 41, 48],
    ])
  })
})
