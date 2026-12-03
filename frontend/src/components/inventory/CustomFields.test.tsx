import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import CustomFieldsSettings from '../admin/CustomFieldsSettings'
import SpoolCard from './SpoolCard'
import { EditFilamentModal, EditSpoolModal } from './SpoolEditModals'
import { CreateSpoolModal } from './SpoolModals'
import { SpoolCustomFieldFilters, serializeSpoolCustomFilters } from './CustomFieldsInputs'
import type { CustomFieldDefinition, Spool } from '../../types'

const cfApi = vi.hoisted(() => ({
  list: vi.fn(),
  create: vi.fn(),
  update: vi.fn(),
  remove: vi.fn(),
}))

vi.mock('../../api/inventory', async () => {
  const actual = await vi.importActual<typeof import('../../api/inventory')>('../../api/inventory')
  return { ...actual, customFields: cfApi }
})
vi.mock('../../api', async () => {
  const actual = await vi.importActual<typeof import('../../api')>('../../api')
  return {
    ...actual,
    config: { get: vi.fn().mockResolvedValue({ farm_timezone_effective: { zone: 'America/New_York' } }) },
    customFields: cfApi,
  }
})
vi.mock('../../permissions', () => ({ canDo: () => true, getCurrentUser: () => ({ id: 1, role: 'admin', group_id: null }) }))
vi.mock('./PurchaseEvidenceModal', () => ({
  default: () => null,
  PurchaseFields: () => null,
  PURCHASE_CURRENCIES: ['USD'],
  validPurchaseDecimal: () => true,
  purchaseAudience: () => 'admin:1',
}))
vi.mock('./OpenCatalogueSearch', () => ({ default: () => null }))

const ALL_TYPE_DEFS: CustomFieldDefinition[] = [
  { id: 1, entity: 'spool', org_id: null, key: 'note_text', label: 'Batch note', field_type: 'text', choices: null, multi_choice: false, sort_order: 0, created_at: '2026-12-02T00:00:00Z', can_edit: true },
  { id: 2, entity: 'spool', org_id: null, key: 'dry_cycles', label: 'Dry cycles', field_type: 'integer', choices: null, multi_choice: false, sort_order: 1, created_at: '2026-12-02T00:00:00Z', can_edit: true },
  { id: 3, entity: 'spool', org_id: null, key: 'temp_band', label: 'Temp band', field_type: 'integer_range', choices: null, multi_choice: false, sort_order: 2, created_at: '2026-12-02T00:00:00Z', can_edit: true },
  { id: 4, entity: 'spool', org_id: null, key: 'moisture_pct', label: 'Moisture %', field_type: 'float', choices: null, multi_choice: false, sort_order: 3, created_at: '2026-12-02T00:00:00Z', can_edit: true },
  { id: 5, entity: 'spool', org_id: null, key: 'flow_band', label: 'Flow band', field_type: 'float_range', choices: null, multi_choice: false, sort_order: 4, created_at: '2026-12-02T00:00:00Z', can_edit: true },
  { id: 6, entity: 'spool', org_id: null, key: 'inspected_at', label: 'Inspected at', field_type: 'datetime', choices: null, multi_choice: false, sort_order: 5, created_at: '2026-12-02T00:00:00Z', can_edit: true },
  { id: 7, entity: 'spool', org_id: null, key: 'annealed', label: 'Annealed', field_type: 'boolean', choices: null, multi_choice: false, sort_order: 6, created_at: '2026-12-02T00:00:00Z', can_edit: true },
  { id: 8, entity: 'spool', org_id: null, key: 'grade', label: 'Grade', field_type: 'choice', choices: ['A', 'B'], multi_choice: false, sort_order: 7, created_at: '2026-12-02T00:00:00Z', can_edit: true },
  { id: 9, entity: 'spool', org_id: null, key: 'flags', label: 'Flags', field_type: 'choice', choices: ['Dry', 'QA'], multi_choice: true, sort_order: 8, created_at: '2026-12-02T00:00:00Z', can_edit: true },
]

function makeClient() {
  return new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
}

function mount(ui: React.ReactNode, client = makeClient()) {
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>{ui}</MemoryRouter>
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  cfApi.list.mockResolvedValue([])
})

afterEach(() => cleanup())

it('Settings Custom fields panel lists, adds, edits with 409 force, reorders, and confirms delete', async () => {
  const initial: CustomFieldDefinition[] = [
    { id: 1, entity: 'spool', org_id: null, key: 'shelf_bin', label: 'Shelf bin', field_type: 'text', choices: null, multi_choice: false, sort_order: 0, created_at: '2026-12-02T00:00:00Z', can_edit: true },
    { id: 2, entity: 'spool', org_id: null, key: 'grade', label: 'Grade', field_type: 'choice', choices: ['A', 'B'], multi_choice: false, sort_order: 1, created_at: '2026-12-02T00:00:00Z', can_edit: true },
  ]
  cfApi.list.mockResolvedValue(initial)
  cfApi.create.mockResolvedValue({ id: 3, entity: 'spool', org_id: null, key: 'lot_ref', label: 'Lot ref', field_type: 'text', choices: null, multi_choice: false, sort_order: 2, created_at: '2026-12-02T00:00:00Z', can_edit: true })
  cfApi.update.mockResolvedValue(initial[0])
  cfApi.remove.mockResolvedValue(undefined)

  mount(<CustomFieldsSettings />)
  expect(await screen.findByText('Shelf bin')).toBeInTheDocument()
  expect(screen.getByText('Grade')).toBeInTheDocument()

  // Switch to Filaments tab and back to Spools
  fireEvent.click(screen.getByRole('button', { name: 'Filaments' }))
  await waitFor(() => expect(cfApi.list).toHaveBeenCalledWith('filament'))
  fireEvent.click(screen.getByRole('button', { name: 'Spools' }))

  // Add a field
  fireEvent.click(screen.getByRole('button', { name: 'Add custom field' }))
  const dialog = screen.getByRole('dialog')
  fireEvent.change(within(dialog).getByLabelText('Label'), { target: { value: 'Lot ref' } })
  fireEvent.change(within(dialog).getByLabelText('Key'), { target: { value: 'lot_ref' } })
  fireEvent.click(within(dialog).getByRole('button', { name: 'Add field' }))
  await waitFor(() => expect(cfApi.create).toHaveBeenCalledWith(expect.objectContaining({
    entity: 'spool', key: 'lot_ref', label: 'Lot ref', field_type: 'text',
  })))

  // Reorder
  fireEvent.click(screen.getByRole('button', { name: 'Move Grade up' }))
  await waitFor(() => expect(cfApi.update).toHaveBeenCalledWith(2, { sort_order: 0 }))

  // Edit choice with 409 conflict then force
  const conflict = Object.assign(new Error('2 spools still use removed choice(s).'), {
    status: 409,
    detail: { message: '2 spools still use removed choice(s).', count: 2, removed_choices: ['B'] },
  })
  cfApi.update.mockRejectedValueOnce(conflict).mockResolvedValueOnce({ ...initial[1], choices: ['A'] })
  fireEvent.click(screen.getByRole('button', { name: 'Edit Grade' }))
  const editDialog = screen.getByRole('dialog')
  fireEvent.change(within(editDialog).getByLabelText('Choices (one per line)'), { target: { value: 'A' } })
  fireEvent.click(within(editDialog).getByRole('button', { name: 'Save changes' }))
  expect(await within(editDialog).findByText(/2 spools still use removed choice/)).toBeInTheDocument()
  fireEvent.click(within(editDialog).getByRole('button', { name: 'Remove choices anyway' }))
  await waitFor(() => expect(cfApi.update).toHaveBeenLastCalledWith(2, expect.objectContaining({ choices: ['A'], force: true })))

  // Delete confirmation text mentions non-rewriting & re-creating with same key/type
  fireEvent.click(screen.getByRole('button', { name: 'Delete Shelf bin' }))
  const delDialog = screen.getByRole('dialog')
  expect(within(delDialog).getByText(/Existing spool and filament records are not rewritten/)).toBeInTheDocument()
  expect(within(delDialog).getByText(/same key and type will show them again/)).toBeInTheDocument()
  fireEvent.click(within(delDialog).getByRole('button', { name: 'Delete field' }))
  await waitFor(() => expect(cfApi.remove).toHaveBeenCalledWith(1))
})

it('Spool and filament forms render every field type under More details and submit typed values', async () => {
  cfApi.list.mockImplementation(async (entity: string) =>
    entity === 'spool' ? ALL_TYPE_DEFS : [{ ...ALL_TYPE_DEFS[0], entity: 'filament', key: 'spec_code', label: 'Spec code' }]
  )
  const onSaveSpool = vi.fn()
  mount(
    <EditSpoolModal
      spool={{ id: 10, filament_id: 1, filament_brand: 'Bambu', filament_name: 'PLA', filament_material: 'PLA', remaining_weight_g: 800, spool_weight_g: 250, low_stock_threshold_g: 50, custom_fields: {} }}
      onClose={() => {}}
      onSave={onSaveSpool}
    />,
  )

  expect(await screen.findByText('More details')).toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('Batch note'), { target: { value: 'Line 1\nLine 2' } })
  fireEvent.change(screen.getByLabelText('Dry cycles'), { target: { value: '3' } })
  fireEvent.change(screen.getByLabelText('Temp band minimum'), { target: { value: '200' } })
  fireEvent.change(screen.getByLabelText('Temp band maximum'), { target: { value: '220' } })
  fireEvent.change(screen.getByLabelText('Moisture %'), { target: { value: '12.5' } })
  fireEvent.change(screen.getByLabelText('Flow band minimum'), { target: { value: '0.95' } })
  fireEvent.change(screen.getByLabelText('Flow band maximum'), { target: { value: '1.05' } })
  fireEvent.change(screen.getByLabelText(/Inspected at \(America\/New_York\)/), { target: { value: '2026-12-02T10:30' } })
  fireEvent.change(screen.getByLabelText('Annealed'), { target: { value: 'true' } })
  fireEvent.change(screen.getByLabelText('Grade'), { target: { value: 'A' } })
  fireEvent.click(screen.getByRole('checkbox', { name: 'Dry' }))
  fireEvent.click(screen.getByRole('checkbox', { name: 'QA' }))

  fireEvent.submit(screen.getByRole('dialog').querySelector('form')!)
  expect(onSaveSpool).toHaveBeenCalledWith(expect.objectContaining({
    custom_fields: {
      note_text: 'Line 1\nLine 2',
      dry_cycles: 3,
      temp_band: [200, 220],
      moisture_pct: 12.5,
      flow_band: [0.95, 1.05],
      inspected_at: '2026-12-02T15:30:00.000Z',
      annealed: true,
      grade: 'A',
      flags: ['Dry', 'QA'],
    },
  }))

  cleanup()
  const onSaveFilament = vi.fn()
  mount(<EditFilamentModal filament={{ id: 'lib_1', brand: 'Bambu', name: 'PLA', material: 'PLA', custom_fields: {} }} onClose={() => {}} onSave={onSaveFilament} />)
  expect(await screen.findByLabelText('Spec code')).toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('Spec code'), { target: { value: 'SPEC-9' } })
  fireEvent.submit(screen.getByRole('dialog').querySelector('form')!)
  expect(onSaveFilament).toHaveBeenCalledWith(expect.objectContaining({ custom_fields: { spec_code: 'SPEC-9' } }))

  cleanup()
  const client = makeClient()
  client.setQueryData(['auth', 'me'], { id: 1, role: 'admin', group_id: null })
  const onCreate = vi.fn()
  mount(<CreateSpoolModal filaments={[{ id: 1, brand: 'Bambu', name: 'PLA', material: 'PLA' }]} onClose={() => {}} onCreate={onCreate} />, client)
  expect(await screen.findByLabelText('Batch note')).toBeInTheDocument()
})

it('SpoolCard displays non-empty custom field values and SpoolCustomFieldFilters hides when empty', () => {
  const { container } = mount(
    <SpoolCustomFieldFilters definitions={[]} state={{}} onChange={() => {}} farmZone="UTC" />,
  )
  expect(container.firstChild).toBeNull()

  const onChange = vi.fn()
  mount(
    <SpoolCustomFieldFilters definitions={ALL_TYPE_DEFS.slice(0, 2)} state={{ note_text: 'abc' }} onChange={onChange} farmZone="UTC" />,
  )
  expect(screen.getByLabelText('Batch note')).toHaveValue('abc')
  expect(serializeSpoolCustomFilters(ALL_TYPE_DEFS, { inspected_at: { start: '2026-12-02T10:00', end: '' }, note_text: 'abc' }, 'America/New_York')).toEqual({
    note_text: 'abc',
    inspected_at: '2026-12-02T15:00:00.000Z|',
  })

  cleanup()
  mount(
    <SpoolCard
      spool={{
        id: 1,
        status: 'active',
        filament_brand: 'Bambu',
        filament_name: 'PLA',
        filament_material: 'PLA',
        custom_fields: { note_text: 'Shelf A', temp_band: [200, 220], annealed: true, flags: ['Dry', 'QA'] },
      } as unknown as Spool}
      customFieldDefs={ALL_TYPE_DEFS}
      onLoad={() => {}} onUnload={() => {}} onUse={() => {}} onArchive={() => {}} onEdit={() => {}} onDry={() => {}}
    />,
  )
  expect(screen.getByText('Batch note:')).toBeInTheDocument()
  expect(screen.getByText('Shelf A')).toBeInTheDocument()
  expect(screen.getByText('200 – 220')).toBeInTheDocument()
  expect(screen.getByText('Yes')).toBeInTheDocument()
  expect(screen.getByText('Dry, QA')).toBeInTheDocument()
  expect(screen.queryByText('Dry cycles:')).not.toBeInTheDocument()
})
