import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { config, printers, spools } from '../../api'
import QRScannerModal from './QRScannerModal'
import CustomFieldsSettings from '../admin/CustomFieldsSettings'
import SpoolCard from './SpoolCard'
import { EditFilamentModal, EditSpoolModal } from './SpoolEditModals'
import { CreateSpoolModal } from './SpoolModals'
import { CustomFieldsDisplay, SpoolCustomFieldFilters, useSpoolCustomFilters, effectiveDefinitions } from './CustomFieldsInputs'
import type { CustomFieldDefinition, Spool } from '../../types'

const cfApi = vi.hoisted(() => ({
  list: vi.fn(),
  create: vi.fn(),
  update: vi.fn(),
  remove: vi.fn(),
  reorder: vi.fn(),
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

function FilterHarness({ definitions }: { definitions: CustomFieldDefinition[] }) {
  const { custom, controls } = useSpoolCustomFilters(definitions)
  return <><SpoolCustomFieldFilters {...controls} />{definitions.length > 0 && <output>{JSON.stringify(custom)}</output>}</>
}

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
  initial[0].sort_order = 5
  initial[1].sort_order = 10
  const third = { ...initial[0], id: 3, key: 'third', label: 'C', sort_order: 10 }
  cfApi.list.mockResolvedValue([third, ...initial])
  cfApi.reorder.mockImplementation(async ({ ids }: { ids: number[] }) => {
    cfApi.list.mockResolvedValue([third, ...initial].map(d => ({ ...d, sort_order: ids.indexOf(d.id) + 1 })))
  })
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
  const labels = () => screen.getAllByRole('button', { name: /^Edit / }).map(button => button.getAttribute('aria-label'))
  expect(labels()).toEqual(['Edit Shelf bin', 'Edit Grade', 'Edit C'])
  fireEvent.click(screen.getByRole('button', { name: 'Move C up' }))
  await waitFor(() => expect(cfApi.reorder).toHaveBeenCalledExactlyOnceWith({ entity: 'spool', org_id: null, ids: [1, 3, 2] }))
  await waitFor(() => expect(labels()).toEqual(['Edit Shelf bin', 'Edit C', 'Edit Grade']))
  expect(cfApi.update).not.toHaveBeenCalled()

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
  cfApi.list.mockResolvedValue([...ALL_TYPE_DEFS, { ...ALL_TYPE_DEFS[0], id: 10, key: 'constructor', label: 'Maker' }])
  const onCreate = vi.fn()
  mount(<CreateSpoolModal filaments={[{ id: 1, brand: 'Bambu', name: 'PLA', material: 'PLA' }]} onClose={() => {}} onCreate={onCreate} />, client)
  expect(await screen.findByLabelText('Maker')).toHaveValue('')
  expect(cfApi.list).toHaveBeenCalledWith('spool', { spool_id: 10 })
  expect(cfApi.list).toHaveBeenCalledWith('spool', { for_new: true })
  fireEvent.change(screen.getByLabelText('Filament'), { target: { value: '1' } })
  const form = screen.getByRole('dialog').querySelector('form')!
  fireEvent.submit(form)
  expect(onCreate.mock.calls[0][0]).not.toHaveProperty('custom_fields')
  fireEvent.change(screen.getByLabelText('Dry cycles'), { target: { value: '3' } })
  fireEvent.submit(form)
  expect(onCreate.mock.calls[1][0].custom_fields).toEqual({ dry_cycles: 3 })
})

it('SpoolCard displays non-empty custom field values and SpoolCustomFieldFilters hides when empty', () => {
  const { container } = mount(
    <FilterHarness definitions={[]} />,
  )
  expect(container.firstChild).toBeNull()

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


it('renders stored instants when farm time arrives and submits only edited keys', async () => {
  let resolve!: (value: { farm_timezone_effective: { zone: string } }) => void
  vi.mocked(config.get).mockImplementationOnce(() => new Promise(done => { resolve = done }))
  cfApi.list.mockResolvedValue(ALL_TYPE_DEFS)
  const save = vi.fn()
  mount(<EditSpoolModal spool={{ id: 4, remaining_weight_g: 500, custom_fields: {
    note_text: '  preserve original', inspected_at: '2026-12-02T15:30:00Z', grade: 'retired',
  } }} onClose={() => {}} onSave={save} />)
  expect(await screen.findByLabelText(/Inspected at .*Loading farm time/)).toBeDisabled()
  await act(() => resolve({ farm_timezone_effective: { zone: 'America/New_York' } }))
  const when = await screen.findByLabelText(/Inspected at .*New_York/)
  expect(when).toHaveValue('2026-12-02T10:30')
  fireEvent.change(screen.getByLabelText('Dry cycles'), { target: { value: '2' } })
  const form = when.closest('form')!
  fireEvent.submit(form)
  expect(save.mock.lastCall[0].custom_fields).toEqual({ dry_cycles: 2 })
  fireEvent.change(when, { target: { value: '2026-12-02T11:15' } })
  fireEvent.change(screen.getByLabelText('Batch note'), { target: { value: '' } })
  fireEvent.submit(form)
  expect(save.mock.lastCall[0].custom_fields).toEqual({
    dry_cycles: 2, inspected_at: '2026-12-02T16:15:00.000Z', note_text: null,
  })
})

it('leaves an unparseable stored datetime empty and omits it on save', async () => {
  cfApi.list.mockResolvedValue([ALL_TYPE_DEFS[5]])
  const save = vi.fn()
  mount(<EditSpoolModal spool={{ id: 4, remaining_weight_g: 500, custom_fields: {
    inspected_at: 'invalid',
  } }} onClose={() => {}} onSave={save} />)
  const when = await screen.findByLabelText(/Inspected at .*New_York/)
  expect(when).toHaveValue('')
  fireEvent.submit(when.closest('form')!)
  expect(save).toHaveBeenCalledTimes(1)
  expect(save.mock.calls[0][0]).not.toHaveProperty('custom_fields')
})

it.each(['form', 'filters'])('retries a failed farm time request in the %s', async surface => {
  vi.mocked(config.get).mockRejectedValueOnce(new Error('Unavailable'))
  const definitions = [ALL_TYPE_DEFS[5]]
  cfApi.list.mockResolvedValue(definitions)
  mount(surface === 'form'
    ? <EditSpoolModal spool={{ id: 4, remaining_weight_g: 500 }} onClose={() => {}} onSave={vi.fn()} />
    : <FilterHarness definitions={definitions} />)
  expect(await screen.findByText('Farm time could not be loaded.')).toBeVisible()
  const field = screen.getByLabelText(surface === 'form' ? /^Inspected at/ : 'Inspected at from')
  expect(field).toBeDisabled()
  expect(screen.queryByText(/Loading farm time/)).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
  await waitFor(() => expect(field).toBeEnabled())
  expect(screen.queryByText('Farm time could not be loaded.')).toBeNull()
  expect(config.get).toHaveBeenCalledTimes(2)
})

it('combines mixed types into one text filter and sends its key once', async () => {
  const definitions = [
    { ...ALL_TYPE_DEFS[0], key: 'size', label: 'Size' },
    { ...ALL_TYPE_DEFS[1], key: 'size', label: 'Local size', org_id: 12 },
  ]
  mount(<FilterHarness definitions={definitions} />)
  expect(screen.queryAllByRole('spinbutton')).toHaveLength(0)
  const size = screen.getByRole('textbox', { name: 'Size / Local size' })
  fireEvent.change(size, { target: { value: '10' } })
  await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('{"size":"10"}'))
  const fetch = vi.fn().mockResolvedValue(Response.json([]))
  vi.stubGlobal('fetch', fetch)
  try {
    await spools.list({ custom: JSON.parse(screen.getByRole('status').textContent!) })
    const url = new URL(fetch.mock.calls[0][0], 'http://localhost')
    expect(url.searchParams.getAll('custom.size')).toEqual(['10'])
  } finally {
    vi.unstubAllGlobals()
  }
})

it('uses one choice filter for matching types and labels across organizations', () => {
  const shared = ALL_TYPE_DEFS[7]
  mount(<FilterHarness definitions={[shared, { ...shared, id: 99, org_id: 12, choices: ['B', 'C'] }]} />)
  const grade = screen.getByRole('combobox', { name: 'Grade' })
  expect(within(grade).getAllByRole('option').map(item => item.textContent)).toEqual(['Any', 'A', 'B', 'C'])
})

it('selects the effective label and type per spool owner', () => {
  const shared = ALL_TYPE_DEFS[0]
  const local = { ...ALL_TYPE_DEFS[2], key: shared.key, org_id: 12 }
  const defs = [local, shared]
  expect(effectiveDefinitions(defs, 12)).toEqual([local])
  expect(effectiveDefinitions(defs, 13)).toEqual([shared])
  expect(effectiveDefinitions(defs, null)).toEqual([shared])
})

it('keeps the last valid datetime filter across a daylight-saving gap', async () => {
  mount(<FilterHarness definitions={ALL_TYPE_DEFS} />)
  const start = screen.getByLabelText('Inspected at from')
  await waitFor(() => expect(start).toBeEnabled())
  fireEvent.change(start, { target: { value: '2026-03-08T01:30' } })
  expect(screen.getByRole('status')).toHaveTextContent('2026-03-08T06:30:00.000Z|')
  fireEvent.change(start, { target: { value: '2026-03-08T02:30' } })
  expect(screen.getByRole('alert')).toHaveTextContent('That time does not exist on that day.')
  expect(screen.getByRole('status')).toHaveTextContent('2026-03-08T06:30:00.000Z|')
})

it('looks up the scanned spool definitions and displays its custom values', async () => {
  cfApi.list.mockResolvedValue([ALL_TYPE_DEFS[0]])
  vi.spyOn(printers, 'list').mockResolvedValue([])
  vi.spyOn(spools, 'lookup').mockResolvedValue({ id: 87, name: 'PLA', custom_fields: { note_text: 'Scanned batch' } } as any)
  mount(<QRScannerModal isOpen onClose={() => {}} />)
  const input = await screen.findByPlaceholderText(/SPL-/i)
  fireEvent.change(input, { target: { value: 'SPL-87' } })
  fireEvent.click(screen.getByRole('button', { name: /look up/i }))
  expect(await screen.findByText('Scanned batch')).toBeInTheDocument()
  expect(screen.getByText('Batch note:')).toBeInTheDocument()
  expect(cfApi.list).toHaveBeenCalledWith('spool', { spool_id: 87 })
})


it('encodes the plus sign in an offset datetime filter', async () => {
  const fetch = vi.fn().mockResolvedValue(Response.json([]))
  vi.stubGlobal('fetch', fetch)
  try {
    await spools.list({ custom: { inspected_at: '2026-12-02T10:30:00+02:00|' } })
    expect(fetch.mock.calls[0][0]).toContain('custom.inspected_at=2026-12-02T10%3A30%3A00%2B02%3A00%7C')
  } finally {
    vi.unstubAllGlobals()
  }
})

it('applies text exactly 250 ms after the last edit', () => {
  vi.useFakeTimers()
  try {
    mount(<FilterHarness definitions={[ALL_TYPE_DEFS[0]]} />)
    const input = screen.getByLabelText('Batch note')
    fireEvent.change(input, { target: { value: 'first' } })
    act(() => vi.advanceTimersByTime(200))
    fireEvent.change(input, { target: { value: 'second' } })
    act(() => vi.advanceTimersByTime(249))
    expect(screen.getByRole('status')).toHaveTextContent('{}')
    act(() => vi.advanceTimersByTime(1))
    expect(screen.getByRole('status')).toHaveTextContent('{"note_text":"second"}')
  } finally {
    vi.useRealTimers()
  }
})


it('reads farm config only for a displayed datetime and requires a provider for forms', async () => {
  const view = render(<CustomFieldsDisplay definitions={ALL_TYPE_DEFS} values={{ note_text: 'Shelf A' }} />)
  expect(screen.getByText('Shelf A')).toBeInTheDocument()
  expect(config.get).not.toHaveBeenCalled()
  view.unmount()
  expect(() => render(<EditFilamentModal filament={null} onSave={() => {}} onClose={() => {}} />))
    .toThrow(/No QueryClient/)
  mount(<CustomFieldsDisplay definitions={ALL_TYPE_DEFS} values={{ inspected_at: '2026-12-02T15:30:00Z' }} />)
  await waitFor(() => expect(config.get).toHaveBeenCalledTimes(1))
})


it('requests record and creation definitions separately and preserves management scope', async () => {
  const { customFields } = await vi.importActual<typeof import('../../api/inventory')>('../../api/inventory')
  const fetch = vi.fn(async (_url: string) => Response.json([]))
  vi.stubGlobal('fetch', fetch)
  try {
    await customFields.list('spool', { for_new: true })
    await customFields.list('spool', { spool_id: 7 })
    await customFields.list('spool', 3)
    expect(fetch.mock.calls.map(([url]) => url)).toEqual([
      '/api/custom-fields?entity=spool&for_new=true',
      '/api/custom-fields?entity=spool&spool_id=7',
      '/api/custom-fields?entity=spool&org_id=3',
    ])
  } finally {
    vi.unstubAllGlobals()
  }
})
