import { afterEach, expect, it } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import { I18nProvider } from '../../contexts/I18nContext'
import { loadLocale } from '../../i18n/translate'
import StatusBadge, { PrinterStatusBadge, printerBadgeStatus } from './StatusBadge'

afterEach(() => { cleanup(); document.documentElement.className = ''; delete document.documentElement.dataset.themeFamily })
it.each([
  ['RUNNING', 'Printing'], ['PRINTING', 'Printing'], ['PREPARING', 'Printing'], ['IDLE', 'Ready'], ['FINISH', 'Ready'],
  ['completed', 'Ready'], ['done', 'Ready'], ['approved', 'Ready'], ['online', 'Ready'], ['ready', 'Ready'],
  ['PAUSE', 'Needs you'], ['paused', 'Needs you'], ['failed', 'Needs you'], ['error', 'Needs you'], ['rejected', 'Needs you'],
  ['OFFLINE', 'Offline'], ['cancelled', 'Cancelled'], ['unknown', 'Unknown'],
  ['pending', 'Queued'], ['scheduled', 'Queued'], ['queued', 'Queued'],
  ['waiting_on_you', 'Waiting on you'], ['awaiting_approval', 'Waiting on you'], ['awaiting_clearance', 'Waiting on you'],
  ['needs-you', 'Needs you'], ['', 'Unknown'], ['new firmware state', 'new firmware state'],
])('Foundry always renders words for %s', (status, label) => {
  document.documentElement.dataset.themeFamily = 'foundry'
  render(<StatusBadge status={status} />)
  expect(screen.getByText(label)).toBeVisible()
  expect(screen.getByText(label)).toHaveClass('foundry-status')
})
it('retains the existing generic Classic badge classes and wording', () => {
  const { container } = render(<StatusBadge status="running" />)
  expect(screen.getByText('running')).toHaveClass('capitalize', 'font-medium')
  expect(container.firstChild).toHaveClass('text-[var(--status-printing)]')
  expect(container.querySelector('.foundry-status')).toBeNull()
})
it('keeps an explicit Foundry label and the category derived from status', () => {
  document.documentElement.dataset.themeFamily = 'foundry'
  render(<StatusBadge status="busy" label="In progress" rawLabel="BUSY" />)
  expect(screen.getByText('In progress')).toHaveAttribute('data-status', 'neutral')
})
it('wraps only printer connection reasons on Foundry offline badges', () => {
  document.documentElement.dataset.themeFamily = 'foundry'
  render(<>
    <StatusBadge status="offline" label="Disconnected" />
    <PrinterStatusBadge printer={{ gcode_state: 'OFFLINE' }} />
    <PrinterStatusBadge printer={{ gcode_state: 'OFFLINE', connection_issue: 'auth' }} />
  </>)
  expect(screen.getByText('Offline: sign-in refused')).toHaveClass('!whitespace-normal')
  expect(screen.getByText('Offline')).not.toHaveClass('!whitespace-normal')
  expect(screen.getByText('Disconnected')).not.toHaveClass('!whitespace-normal')
})
it('keeps printer connection reasons in English unless localized', async () => {
  document.documentElement.dataset.themeFamily = 'foundry'
  await loadLocale('de')
  localStorage.setItem('odin-locale', 'de')
  const printer = { gcode_state: 'OFFLINE', connection_issue: 'auth' } as const
  try {
    render(<I18nProvider localOnly>
      <PrinterStatusBadge printer={printer} testId="default" />
      <PrinterStatusBadge localized printer={printer} testId="localized" />
    </I18nProvider>)
    expect(screen.getByTestId('localized')).toHaveTextContent('Offline: Anmeldung abgelehnt')
    expect(screen.getByTestId('default')).toHaveTextContent('Offline: sign-in refused')
  } finally {
    localStorage.removeItem('odin-locale')
  }
})
it.each(['light', 'high-contrast'])('keeps Classic markup verbatim in the %s fallback', mode => {
  document.documentElement.dataset.themeFamily = 'foundry'; document.documentElement.classList.add(mode)
  const classic = <div className="legacy"><span>Online</span></div>
  const { container } = render(<StatusBadge status="idle" classic={classic} />)
  expect(container.innerHTML).toBe('<div class="legacy"><span>Online</span></div>')
})
it.each([
  ['runout', undefined, 'needs you'], ['failed', true, 'needs you'], ['failed', false, 'ready'],
  ['PAUSED', false, 'needs you'], ['RUNNING', true, 'needs you'], ['PRINTING', false, 'printing'],
  ['IDLE', false, 'ready'], ['PREPARE', undefined, 'printing'], ['SLICING', undefined, 'SLICING'],
  ['new state', true, 'needs you'], ['new state', undefined, 'new state'], ['', undefined, 'unknown'],
] as const)('resolves printer state %s with attention %s to %s', (state, flag, expected) => {
  const printer = { gcode_state: state, state_needs_attention: flag }
  expect(printerBadgeStatus(printer, true)).toBe(expected)
  expect(printerBadgeStatus({ ...printer, hms_errors: ['fault'] }, true)).toBe('needs you')
  expect(printerBadgeStatus({ ...printer, hms_errors: ['fault'] }, false)).toBe('offline')
})

it('prioritizes offline and errors over stale ready/printing telemetry', () => {
  expect(printerBadgeStatus({ gcode_state: 'RUNNING' }, false)).toBe('offline')
  expect(printerBadgeStatus({ gcode_state: 'IDLE', hms_errors: ['fault'] }, true)).toBe('needs you')
  expect(printerBadgeStatus({}, true)).toBe('unknown')
})

it.each(['offline', 'unknown', 'cancelled', 'new firmware state'])('%s uses a neutral Foundry badge, without asking for intervention', status => {
  document.documentElement.dataset.themeFamily = 'foundry'
  const { container } = render(<StatusBadge status={status} />)
  expect(container.firstChild).toHaveAttribute('data-status', 'neutral')
  expect(screen.queryByText(/Needs you/)).not.toBeInTheDocument()
})
it.each(['error', 'paused', 'attention'])('%s requires a person in Foundry', status => {
  document.documentElement.dataset.themeFamily = 'foundry'
  render(<StatusBadge status={status} />)
  expect(screen.getByText('Needs you')).toHaveAttribute('data-status', 'needsYou')
})
