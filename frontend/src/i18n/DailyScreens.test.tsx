import '../test/preloadLocales'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import { I18nProvider, useTranslation } from '../contexts/I18nContext'
import NeedsYouBanner from '../components/foundry/NeedsYouBanner'
import PrinterCard from '../components/printers/PrinterCard'
import JobRow from '../components/jobs/JobRow'
import PlateCleared from '../components/printers/PlateCleared'
import PowerCutDialog from '../components/printers/PowerCutDialog'
import PrintProgress from '../components/printers/PrintProgress'
import AmsDrying from '../components/printers/AmsDrying'
import { translator } from './translate'
import de from './de.json'
import ja from './ja.json'

vi.mock('../permissions', () => ({ canDo: () => true, canAccessPage: () => false, getCurrentUser: () => null }))
vi.mock('../api', async original => ({ ...await original<object>(), fetchAPI: async () => ({}) }))

function Switch() {
  const { setLocale } = useTranslation()
  return <>{['de', 'ja'].map(code => <button key={code} onClick={() => void setLocale(code)}>{code}</button>)}</>
}

afterEach(() => { cleanup(); localStorage.clear() })

it('places the reading age before the remaining time in Japanese and leaves unknown times unaged', () => {
  localStorage.setItem('odin-locale', 'ja')
  const age = translator('ja')('live.age', { count: 3, minutes: 3 })
  render(<I18nProvider>
    <PrintProgress percent={42} remainingMinutes={61} age={age} />
    <PrintProgress percent={null} remainingMinutes={null} age={age} />
  </I18nProvider>)
  expect(screen.getByText('（3分前）残り1時間1分')).toBeVisible()
  expect(screen.getByText(ja['live.time_unknown'])).toBeVisible()
})

it.each([
  ['ja', 'Orion、Luna、Nova'],
  ['es', 'Orion, Luna y Nova'],
  ['en', 'Orion, Luna and Nova'],
] as const)('lists three printers in the %s power warning', (locale, names) => {
  render(<PowerCutDialog t={translator(locale)} busy={{ busy_printers: ['Orion', 'Luna', 'Nova'], hidden_count: 0 }}
    cancel={vi.fn()} confirm={vi.fn()} />)
  expect(screen.getByRole('alertdialog')).toHaveTextContent(names)
})

it('switches a mounted printer card, job row and attention banner from English to German and Japanese', () => {
  const client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } })
  const printer = { id: 1, name: 'Orion', gcode_state: 'IDLE', last_seen: new Date().toISOString(), filament_slots: [], tags: [] } as any
  const job = { id: 2, status: 'pending', priority: 1, item_name: '<b>Gear</b>', quantity: 1, hold: false, is_locked: false }
  const noop = vi.fn()
  render(<QueryClientProvider client={client}><MemoryRouter><I18nProvider>
    <Switch />
    <PrinterCard printer={printer} allFilaments={[]} spools={[]} onDelete={noop} onEdit={noop}
      onUpdateSlot={noop} onToggleActive={noop} onSyncAms={noop} />
    <table><tbody><JobRow job={job} onAction={noop} isSelected={false} onToggleSelect={noop} /></tbody></table>
    <NeedsYouBanner printers={[{ ...printer, gcode_state: 'PAUSE' }]}
      alerts={[{ printer_id: 1, alert_type: 'print_paused', message: 'HMS 0123', created_at: printer.last_seen } as any]} />
  </I18nProvider></MemoryRouter></QueryClientProvider>)
  const cardButton = screen.getByRole('button', { name: 'Edit printer settings' })
  const row = screen.getByRole('row')
  const banner = screen.getByRole('region', { name: 'Needs you' })
  for (const [code, catalog] of Object.entries({ de, ja })) {
    fireEvent.click(screen.getByRole('button', { name: code }))
    expect(cardButton).toHaveAccessibleName(catalog['card.edit'])
    expect(row).toHaveTextContent(catalog['jobs.pending'])
    expect(row).toHaveTextContent('<b>Gear</b>')
    expect(row.querySelector('b')).toBeNull()
    expect(banner).toHaveAccessibleName(catalog['floor.needs'])
    expect(banner).toHaveTextContent(`Orion · ${catalog['printers.paused']}: HMS 0123`)
  }
  client.clear()
})

it.each(['de', 'es', 'it', 'ja'] as const)('shows complete %s heater, release and power warnings', locale => {
  localStorage.setItem('odin-locale', locale)
  const t = translator(locale)
  const client = new QueryClient()
  const printer = { id: 1, name: 'Orion', wait_for_plate_clear: true,
    plate_clear: { needed: true, has_waiting_job: true, releases_job: { id: 2, name: 'Gear' } } } as any
  const view = render(<QueryClientProvider client={client}><I18nProvider>
    <AmsDrying t={t} units={[{ unit: 0, status: 'heat_out_of_control' } as any]} />
    <PlateCleared printer={printer} />
  </I18nProvider></QueryClientProvider>)
  expect(screen.getByRole('alert')).toHaveTextContent(t('drying.heat'))
  expect(screen.getByText(t('plate.not_clear'))).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: t('plate.clear') }))
  expect(screen.getByRole('dialog')).toHaveTextContent(t('plate.release', { job: 'Gear' }))
  expect(screen.getByRole('button', { name: t('plate.confirm') })).toBeVisible()
  view.unmount()
  render(<PowerCutDialog t={t} busy={{ busy_printers: ['Orion'], hidden_count: 1 }} cancel={vi.fn()} confirm={vi.fn()} />)
  const printers = t('power.list', { first: 'Orion', last: t('power.other', { count: 1 }) })
  expect(screen.getByRole('alertdialog')).toHaveTextContent(t('power.warning', { count: 2, printers }))
  client.clear()
})
