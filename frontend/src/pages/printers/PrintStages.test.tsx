import '../../test/preloadLocales'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, expect, it, vi } from 'vitest'
import de from '../../i18n/de.json'
import { I18nProvider } from '../../contexts/I18nContext'
import PrinterCard from '../../components/printers/PrinterCard'
import { PrinterInfoPanel } from '../../components/printers/PrinterPanels'
import { PrinterCard as DashboardCard } from '../dashboard/Dashboard'
import Printers from './Printers'

vi.mock('../../LicenseContext', () => ({ useLicense: () => ({ isPro: true, atPrinterLimit: () => false }) }))
vi.mock('../../permissions', () => ({ canDo: () => false, canAccessPage: () => false, getCurrentUser: () => null }))

const active = {
  id: 1, name: 'Alpha', nickname: null, model: null, is_active: true, api_type: 'bambu', api_host: null,
  has_api_key: false, camera_url: null, bed_temp: null, bed_target_temp: null, nozzle_temp: null,
  nozzle_target_temp: null, fan_speed: null, lights_on: null, filament_slots: [], tags: [], machine_type: null,
  last_seen: new Date().toISOString(), gcode_state: 'RUNNING', print_stage: 'Auto bed leveling',
}
const idle = { ...active, id: 2, name: 'Beta', gcode_state: 'IDLE', print_stage: 'Idle' }

function show(children: React.ReactNode) {
  localStorage.setItem('odin-locale', 'de')
  const client = new QueryClient({ defaultOptions: { queries: { enabled: false, retry: false } } })
  client.setQueryData(['printers', null], [active, idle])
  render(<QueryClientProvider client={client}><MemoryRouter>
    <I18nProvider localOnly>{children}</I18nProvider>
  </MemoryRouter></QueryClientProvider>)
  expect(screen.getByText('Automatische Bettnivellierung')).toBeVisible()
  expect(screen.queryByText('Auto bed leveling')).toBeNull()
}

afterEach(() => { cleanup(); localStorage.clear(); sessionStorage.clear() })

it('translates the printer card stage and hides the idle stage', () => {
  const props = { allFilaments: [], spools: [], onDelete: vi.fn(), onToggleActive: vi.fn(),
    onUpdateSlot: vi.fn(), onEdit: vi.fn(), onSyncAms: vi.fn() }
  show(<><PrinterCard printer={active} {...props} /><PrinterCard printer={idle} {...props} /></>)
  expect(screen.getAllByTestId('printer-card')).toHaveLength(2)
  expect(de['stage.idle']).toBeTruthy()
  for (const text of ['Idle', de['stage.idle']]) expect(screen.queryByText(text, { exact: true })).toBeNull()
})

it('shows translated stages in the Printers list and still filters by the raw idle stage', () => {
  show(<Printers />)
  const cards = screen.getAllByTestId('printer-card')
  expect(cards).toHaveLength(2)
  for (const card of cards) for (const text of ['Idle', de['stage.idle']]) expect(card).not.toHaveTextContent(text)
  fireEvent.change(screen.getByLabelText('Drucker nach Status filtern'), { target: { value: 'idle' } })
  expect(screen.getByTestId('printer-card')).toHaveAttribute('data-printer-name', 'Beta')
})

it('translates the dashboard card stage', () => {
  show(<DashboardCard printer={active} hasCamera={false} onCameraClick={vi.fn()} onClick={vi.fn()} />)
})

it('translates the stage in the camera printer panel', () => {
  show(<PrinterInfoPanel printer={active} />)
})
