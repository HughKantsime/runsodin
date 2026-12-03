import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { fetchAPI } from '../../api/client'
import { canDo } from '../../permissions'
import { formatDate } from '../../utils/shared'
import { needsYou } from '../../utils/fleetCounts'
import PlateCleared from '../printers/PlateCleared'
import PrintFailureControl from './PrintFailureControl'
import PrintOutcomePrompt from './PrintOutcomePrompt'
import promptSource from './PrintOutcomePrompt.tsx?raw'

vi.mock('../../api/client', () => ({ fetchAPI: vi.fn() }))
vi.mock('../../permissions', () => ({ canDo: vi.fn(() => true), getCurrentUser: () => ({ role: 'operator', group_id: 1 }) }))
const good = { answer: 'good' as const, by: 'Alex', at: '2026-12-03T12:45:00Z' }
const printer = { id: 9, name: 'Printer', nickname: null, gcode_state: 'FINISH',
  plate_clear: { needed: true, has_waiting_job: false, releases_job: null, last_print_ended_at: good.at },
  last_print_outcome: { print_id: 902, answer: null, by: null, at: null, allowed: true } }
function show(node = <PrintOutcomePrompt printId={902} allowed />) {
  return render(<QueryClientProvider client={new QueryClient()}>{node}</QueryClientProvider>)
}
beforeEach(() => { vi.mocked(fetchAPI).mockReset(); vi.mocked(canDo).mockReturnValue(true) })
afterEach(cleanup)

it('records Good once and displays the author and local time from the response', async () => {
  vi.mocked(fetchAPI).mockResolvedValue({ outcome_answer: good, warnings: [] })
  show()
  expect(screen.getByText('How did the print come out?')).toBeVisible()
  const button = screen.getByRole('button', { name: 'Good' })
  fireEvent.click(button); fireEvent.click(button)
  expect(fetchAPI).toHaveBeenCalledExactlyOnceWith('/print-jobs/902/outcome', {
    method: 'POST', quiet: true, body: JSON.stringify({ answer: 'good' }),
  })
  expect(await screen.findByText(`Marked good by Alex, ${formatDate(good.at)}`)).toBeVisible()
  expect(screen.getByRole('button', { name: 'Change' })).toBeVisible()
})

it('uses the reason form on the printer and can clear the answer', async () => {
  vi.mocked(fetchAPI).mockResolvedValueOnce({ outcome_answer: { ...good, answer: 'reject' }, warnings: [] })
    .mockResolvedValueOnce({ outcome_answer: null, warnings: [] })
  show(<PlateCleared printer={printer} />)
  fireEvent.click(screen.getByRole('button', { name: 'Reject' }))
  const dialog = within(screen.getByRole('dialog', { name: 'Reject print' }))
  expect(dialog.getByRole('button', { name: 'Reject print' })).toBeDisabled()
  fireEvent.change(dialog.getByLabelText('Reason'), { target: { value: 'first_layer' } })
  fireEvent.change(dialog.getByLabelText('Note (optional)'), { target: { value: 'Lifted edge.' } })
  fireEvent.click(dialog.getByRole('button', { name: 'Reject print' }))
  expect(await screen.findByText('Rejected: First layer did not stick')).toBeVisible()
  expect(fetchAPI).toHaveBeenCalledWith('/print-jobs/902/outcome', {
    method: 'POST', quiet: true, body: JSON.stringify({ answer: 'reject', reason: 'first_layer', note: 'Lifted edge.' }),
  })
  fireEvent.click(screen.getByRole('button', { name: 'Change' }))
  fireEvent.click(screen.getByRole('button', { name: 'Clear answer' }))
  expect(await screen.findByText('How did the print come out?')).toBeVisible()
})

it.each(['cutoff', 'viewer'])('history shows the answer as text after %s', mode => {
  vi.mocked(canDo).mockReturnValue(mode !== 'viewer')
  show(<PrintFailureControl printId={902} status="completed" endedAt={good.at} outcomeAnswer={good} outcomeAllowed={mode !== 'cutoff'} />)
  expect(screen.getByText(/Marked good by Alex/)).toBeVisible()
  expect(screen.queryByRole('button')).toBeNull()
})

it('leaves the plate confirmation open when an in-flight Good answer arrives', async () => {
  let finish!: (value: unknown) => void
  vi.mocked(fetchAPI).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  show(<PlateCleared printer={printer} />)
  fireEvent.click(screen.getByRole('button', { name: 'Good' }))
  fireEvent.click(screen.getByRole('button', { name: 'Plate cleared' }))
  finish({ outcome_answer: good, warnings: [] })
  await waitFor(() => expect(screen.getByText(/Marked good by Alex/)).toBeInTheDocument())
  expect(within(screen.getByRole('dialog')).getByText(/Nothing will start/)).toBeVisible()
  expect(needsYou(printer as Parameters<typeof needsYou>[0])).toBe(false)
})

it('omits the printer prompt when the server has no visible finished print', () => {
  show(<PlateCleared printer={{ ...printer, last_print_outcome: null }} />)
  expect(screen.queryByText('How did the print come out?')).toBeNull()
  expect(screen.getByRole('button', { name: 'Plate cleared' })).toBeVisible()
})

it('lets a permitted phone-width web user change a recorded answer', () => {
  vi.stubGlobal('matchMedia', (query: string) => ({ matches: query === '(max-width: 639px)' }))
  try {
    show(<PrintOutcomePrompt printId={902} allowed answer={good} />)
    expect(screen.getByText(/Marked good by Alex/)).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: 'Change' }))
    expect(screen.getByRole('button', { name: 'Good' })).toBeVisible()
    expect(screen.getByRole('button', { name: 'Reject' })).toBeVisible()
  } finally { vi.unstubAllGlobals() }
})

it('keeps viewport gates out of the web prompt', () => {
  expect(promptSource).not.toMatch(/hidden|sm:|md:|useMediaQuery/)
})

it('leaves an unanswered, unavailable history row empty', () => {
  const { container } = show(<PrintFailureControl printId={902} status="completed" endedAt={good.at}
    outcomeAnswer={null} outcomeAllowed={false} />)
  expect(container).toBeEmptyDOMElement()
})

it('keeps warnings through a refetch of the same print and clears them for the next print', async () => {
  const warning = 'Archive 904 was added after the correction; it was left unchanged.'
  vi.mocked(fetchAPI).mockResolvedValue({ outcome_answer: good, warnings: [warning] })
  const client = new QueryClient()
  const prompt = (printId: number, answer: React.ComponentProps<typeof PrintOutcomePrompt>['answer']) =>
    <QueryClientProvider client={client}><PrintOutcomePrompt printId={printId} allowed answer={answer} /></QueryClientProvider>
  const view = render(prompt(902, { ...good, at: '2026-12-02T10:00:00Z', answer: 'reject' }))
  fireEvent.click(screen.getByRole('button', { name: 'Change' }))
  fireEvent.click(screen.getByRole('button', { name: 'Good' }))
  expect(await screen.findByText(warning)).toBeVisible()
  view.rerender(prompt(902, good))
  expect(screen.getByText(warning)).toBeVisible()
  view.rerender(prompt(903, null))
  expect(screen.queryByText(warning)).toBeNull()
})

it('keeps the unanswered printer card read-only for a viewer', () => {
  vi.mocked(canDo).mockReturnValue(false)
  show(<PlateCleared printer={{ ...printer, last_print_outcome: { ...printer.last_print_outcome, allowed: false } }} />)
  expect(screen.getByText('No print outcome recorded.')).toBeVisible()
  expect(screen.queryByRole('button', { name: 'Good' })).toBeNull()
})
