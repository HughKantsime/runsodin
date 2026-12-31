import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { PrinterCard } from './Dashboard'
import cases from '../../../../tests/fixtures/display_state_cases.json'
import { displayState, fleetCounts } from '../../utils/fleetCounts'
import type { Printer } from '../../types'
import { printerStatusCases } from '../../test/printerStatusCases'
beforeEach(() => { vi.useFakeTimers(); vi.setSystemTime(new Date('2026-10-11T12:00:00Z')) })
afterEach(() => { delete document.documentElement.dataset.themeFamily; cleanup(); vi.useRealTimers() })
const printer = { id: 199, name: 'Synthetic dashboard printer', last_seen: '2026-10-11T11:59:59Z', gcode_state: 'RUNNING', filament_slots: [] }
const props = { hasCamera: false, onCameraClick: vi.fn(), onClick: vi.fn() }
it('labels unknown active-job progress instead of inventing measured zero', () => {
 render(<PrinterCard printer={printer} activeJob={{ job_name: 'Synthetic active', progress_percent: null, remaining_minutes: null }} {...props} />)
 expect(screen.getByText('Progress unknown')).toBeInTheDocument()
 expect(screen.getByText('Time remaining unknown')).toBeInTheDocument()
 expect(screen.queryByRole('progressbar')).not.toBeInTheDocument()
})
it.each([{}, { telemetry_at: null }])('preserves zero and carries rounded remaining minutes without a snapshot (%j)', snapshot => {
 render(<PrinterCard printer={{ ...printer, ...snapshot }} activeJob={{ job_name: 'Synthetic active', progress_percent: 0, remaining_minutes: 59.6 }} {...props} />)
 expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '0')
 expect(screen.getByText('1h 0m left')).toBeInTheDocument()
})
it('does not show stale active progress while printer is offline', () => {
 render(<PrinterCard printer={{ ...printer, gcode_state: 'OFFLINE' }} activeJob={{ job_name: 'Synthetic active', progress_percent: 37, remaining_minutes: 125 }} {...props} />)
 expect(screen.queryByText('37%')).not.toBeInTheDocument()
 expect(screen.queryByRole('progressbar')).not.toBeInTheDocument()
})
it('shows the human print name instead of the stored transport filename', () => {
 render(<PrinterCard printer={printer} activeJob={{ display_name: 'Squirtle', job_name: 'odin-dispatch-deadbeef', progress_percent: 10, remaining_minutes: 5 }} {...props} />)
 expect(screen.getByText('Squirtle')).toBeInTheDocument()
 expect(screen.queryByText(/odin-dispatch/)).not.toBeInTheDocument()
})

it.each([['RUNNING', 'Printing'], ['PAUSE', 'Needs you'], ['IDLE', 'Ready'], ['OFFLINE', 'Offline']])('uses the shared Foundry badge for %s once on the dashboard card', (state, label) => {
 document.documentElement.dataset.themeFamily = 'foundry'
 render(<PrinterCard printer={{ ...printer, gcode_state: state }} {...props} />)
 expect(screen.getAllByText(label)).toHaveLength(1)
 for (const badge of screen.getAllByText(label)) expect(badge).toHaveClass('foundry-status')
})

it('keeps the original Foundry footer and temperature layout', () => {
 document.documentElement.dataset.themeFamily = 'foundry'
 const { container } = render(<PrinterCard printer={{ ...printer, gcode_state: 'PAUSE', nozzle_temp: 215 }} {...props} />)
 const readings = container.querySelector('.dashboard-printer-card > div:last-child .printer-number')
 expect(readings).toHaveClass('printer-number flex items-center gap-3 text-[var(--brand-text-secondary)]', { exact: true })
 expect(readings?.parentElement).toHaveClass('flex items-center justify-between text-xs', { exact: true })
})

it.each([['RUNNING', 'Printing'], ['IDLE', 'Idle'], ['OFFLINE', 'Offline']])('restores Classic status %s in both header and footer with original styling', (state, label) => {
 render(<PrinterCard printer={{ ...printer, gcode_state: state }} {...props} />)
 const labels = screen.getAllByText(label)
 expect(labels).toHaveLength(2)
 expect(labels[0].parentElement).toHaveClass('font-medium')
 expect(labels[1].parentElement).toHaveClass('flex', 'items-center', 'gap-1.5')
 expect(labels[1].previousElementSibling).toHaveClass('w-1.5', 'h-1.5', 'rounded-full')
 expect(document.querySelector('.foundry-status')).toBeNull()
})

describe.each(['classic', 'fjord'])('%s dashboard', family => {
 it.each(printerStatusCases)('shows $dashboard on both labels for $name', ({ report, dashboard }) => {
  document.documentElement.dataset.themeFamily = family
  render(<PrinterCard printer={{ ...printer, ...report }} {...props} />)
  const labels = screen.getAllByText(dashboard)
  expect(labels).toHaveLength(2)
  if (dashboard === 'Paused') {
   for (const label of labels) {
    expect(label).toHaveClass('text-[var(--status-warning)]')
    expect(label.previousElementSibling).toHaveClass('bg-[var(--status-warning)]')
   }
   expect(screen.queryByText(/^(Error|Printing)$/)).toBeNull()
  }
  if (dashboard === 'Error') {
   for (const label of labels) {
    expect(label).toHaveClass('text-[var(--status-failed)]')
    expect(label.previousElementSibling).toHaveClass('bg-red-500')
   }
  }
 })
})

it.each(printerStatusCases)('keeps the Foundry dashboard badge for $name', ({ report, foundry }) => {
 document.documentElement.dataset.themeFamily = 'foundry'
 render(<PrinterCard printer={{ ...printer, ...report }} {...props} />)
 expect(screen.getByText(foundry)).toHaveClass('foundry-status')
})

it('shows confirmation instead of frozen values across telemetry and refetch', () => {
 const job = { job_name: 'Bracket', awaiting_confirmation: true, progress_percent: 13, remaining_minutes: 615, current_layer: 6, total_layers: 93 }
 const view = render(<PrinterCard printer={printer} activeJob={job} {...props} />)
 for (const progress_percent of [80, 13]) {
  view.rerender(<PrinterCard printer={printer} activeJob={{ ...job, progress_percent }} {...props} />)
  expect(screen.getByText(/Waiting for print confirmation/)).toBeVisible()
  expect(screen.queryByRole('progressbar')).toBeNull()
  expect(screen.queryByText(/Layer 6\/93/)).toBeNull()
 }
})

it('Classic floor shows the catalogue name with two-line wrapping', () => {
 const name = 'ASA-CF Invented long colour name'
 render(<PrinterCard printer={{ ...printer, filament_slots: [{ slot_number: 1, filament_type: 'ASA-CF', catalogue_name: name, color_hex: '123456' }] }} {...props} />)
 expect(screen.getByText(name)).toHaveClass('line-clamp-2')
 expect(screen.getByText(name)).not.toHaveClass('truncate')
})

it('shows the last printer reading and its age even when the jobs list is behind', () => {
 render(<PrinterCard printer={{ ...printer, telemetry_at: '2026-10-11T11:57:00Z', mc_percent: 42,
   mc_remaining_time: 12, speed_percent: 80, layer_num: 18, total_layer_num: 60 }}
   activeJob={{ job_name: 'Bracket', progress_percent: 10 }} {...props} />)
 expect(screen.getByRole('progressbar', { name: 'Print progress, 42% as of 3 min ago' })).toBeVisible()
 expect(screen.getByText('Layer 18/60 as of 3 min ago')).toBeVisible()
 expect(screen.getByText('12m left as of 3 min ago')).toBeVisible()
 expect(screen.getByText('Last reported speed: 80% as of 3 min ago')).toBeVisible()
})

it.each(cases)('agrees across the old-server fallback, header, and both themes for $api_type $gcode_state', row => {
 const { expected, classic_footer: _footer, ...report } = row
 const current = { ...printer, ...report } as Printer
 expect(displayState(current)).toBe(expected)
 expect(fleetCounts([current])).toEqual({
  printing: Number(expected === 'printing'), ready: Number(expected === 'ready'),
  attention: Number(expected === 'needs_attention' || expected === 'paused'), offline: Number(expected === 'offline'), total: 1,
 })
 const classic = { offline: 'Offline', needs_attention: 'Error', paused: 'Paused', printing: 'Printing' }[expected] ?? 'Idle'
 const view = render(<PrinterCard printer={current} {...props} />)
 expect(screen.getAllByText(classic)).toHaveLength(2)
 view.unmount()
 document.documentElement.dataset.themeFamily = 'foundry'
 render(<PrinterCard printer={current} {...props} />)
 const label = { offline: 'Offline', needs_attention: 'Needs you', paused: 'Needs you', printing: 'Printing', ready: 'Ready', busy: 'Busy' }[expected]
 const raw = report.gcode_state
 const badge = document.querySelector('.foundry-status')
 expect(badge?.textContent).toBe(label ?? (raw && raw !== 'UNKNOWN' ? raw : 'Unknown'))
 if (expected === 'unknown' || expected === 'busy') expect(badge).toHaveAttribute('data-status', 'neutral')
})

it.each(['classic', 'foundry'])('uses a conflicting server state on the %s dashboard and in counts', theme => {
 document.documentElement.dataset.themeFamily = theme
 const current = { ...printer, gcode_state: 'IDLE', display_state: 'paused' } as Printer
 expect(fleetCounts([current]).attention).toBe(1)
 render(<PrinterCard printer={current} {...props} />)
 expect(screen.getAllByText(theme === 'classic' ? 'Paused' : 'Needs you')).toHaveLength(theme === 'classic' ? 2 : 1)
})

it.each(['PAUSE', 'PAUSED', 'ONPAUSE'])('shows the pause cause once on the dashboard for %s', gcode_state => {
 render(<PrinterCard printer={{ ...printer, gcode_state, print_stage: 'Paused: AMS runout' }} {...props} />)
 expect(screen.getByRole('status')).toHaveTextContent('Paused: AMS runout')
 expect(screen.getAllByText('Paused: AMS runout')).toHaveLength(1)
})
