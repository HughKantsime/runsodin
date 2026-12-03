import { StrictMode } from 'react'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import SpoolmanImportModal from './SpoolmanImportModal'
import { UseSpoolModal } from './SpoolModals'
import Spools from '../../pages/inventory/Spools'
import { config, type SpoolmanImportPreview, type SpoolmanImportResult } from '../../api'

const mockState = vi.hoisted(() => ({
  canEdit: true,
  spoolmanUrl: 'http://spoolman.local:7912' as string | null,
  previewImport: vi.fn(),
  confirmImport: vi.fn(),
  listSpools: vi.fn(),
}))

vi.mock('react-hot-toast', () => ({
  default: Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn() }),
}))

vi.mock('../../permissions', () => ({
  canDo: (action: string) => (action === 'spools.edit' ? mockState.canEdit : true),
  getCurrentUser: () => ({ role: mockState.canEdit ? 'operator' : 'viewer' }),
}))

vi.mock('../../contexts/OrgContext', () => ({
  useOrg: () => ({ orgId: 1 }),
}))

vi.mock('./RfidMatchNotice', () => ({ RfidMatches: ({ children }: any) => children }))
vi.mock('./StockReliability', () => ({ default: () => null }))
vi.mock('./SpoolmanLinkConflicts', () => ({ default: () => null }))
vi.mock('./InventoryConflicts', () => ({ default: () => null }))

vi.mock('../../api', () => ({
  spools: {
    list: (...args: unknown[]) => mockState.listSpools(...args),
    linkConflicts: vi.fn().mockResolvedValue([]),
    create: vi.fn(),
    load: vi.fn(),
    unload: vi.fn(),
    use: vi.fn(),
    setSealed: vi.fn(),
    archive: vi.fn(),
    update: vi.fn(),
    logDrying: vi.fn(),
    dryingHistory: vi.fn().mockResolvedValue([]),
  },
  filaments: { list: vi.fn().mockResolvedValue([]) },
  printers: { list: vi.fn().mockResolvedValue([]) },
  bulkOps: { spools: vi.fn() },
  config: {
    get: vi.fn(async () => ({ spoolman_url: mockState.spoolmanUrl })),
  },
  spoolman: {
    previewImport: (...args: unknown[]) => mockState.previewImport(...args),
    confirmImport: (...args: unknown[]) => mockState.confirmImport(...args),
  },
}))

const samplePreview: SpoolmanImportPreview = {
  snapshot: 'snap-abc123',
  custom_fields: { spool: [], filament: [], truncated: false },
  include_archived: false,
  totals: {
    custom_values: 0,
    new: 2,
    linked: 1,
    linked_elsewhere: 1,
    skipped: 1,
    filaments_to_create: 1,
    ignored_values: 2,
  },
  new: [
    {
      spoolman_spool_id: 10,
      custom_fields: {},
      brand: 'Prusament',
      name: 'Jet Black',
      material: 'PLA',
      color_hex: '111111',
      initial_weight_g: 1000,
      remaining_weight_g: 750,
      spool_weight_g: 200,
      archived: false,
      storage_location: 'Shelf A',
      lot_number: 'LOT-1',
      price: 29.99,
      notes: 'Primary roll',
      filament_action: 'create',
      existing_filament_id: null,
      filament_label: 'Prusament Jet Black (PLA)',
      filament_create_key: 'id:101',
      ignored_values: 1,
    },
    {
      spoolman_spool_id: 11,
      custom_fields: {},
      brand: 'Overture',
      name: 'Clear',
      material: 'PETG',
      color_hex: 'EEEEEE',
      initial_weight_g: 1000,
      remaining_weight_g: 600,
      spool_weight_g: 250,
      archived: false,
      storage_location: null,
      lot_number: null,
      price: null,
      notes: null,
      filament_action: 'existing',
      existing_filament_id: 5,
      filament_label: 'Overture Clear (PETG)',
      filament_create_key: null,
      ignored_values: 1,
    },
  ],
  linked: [
    {
      spoolman_spool_id: 12,
      odin_spool_id: 88,
      odin_qr_code: 'SPL-LINKED01',
      brand: 'eSUN',
      name: 'Cold White',
      material: 'PLA+',
      color_hex: 'FFFFFF',
      remaining_weight_g: 400,
    },
  ],
  skipped: [
    {
      spoolman_spool_id: 13,
      brand: 'Bambu Lab',
      name: 'Old Roll',
      material: 'PLA',
      reason_code: 'archived',
      reason: 'Archived in Spoolman.',
    },
  ],
  filaments_to_create: [
    {
      key: 'id:101',
      custom_fields: {},
      spoolman_filament_id: 101,
      brand: 'Prusament',
      name: 'Jet Black',
      material: 'PLA',
      color_hex: '111111',
      density_g_cm3: 1.24,
      diameter_mm: 1.75,
      net_weight_g: 1000,
      empty_spool_weight_g: 200,
      nozzle_temp_min_c: 215,
      nozzle_temp_max_c: 215,
      bed_temp_min_c: 60,
      bed_temp_max_c: 60,
      article_number: 'PRU-01',
      multi_color_hexes: null,
      multi_color_direction: null,
    },
  ],
  ignored_values: 2,
}

const sampleResult: SpoolmanImportResult = {
  custom_values: 0,
  created_spools: 3,
  created_filaments: 1,
  skipped: 4,
  linked: 2,
  linked_elsewhere: 3,
  ignored_values: 2,
  spool_ids: [201],
  filament_ids: [301],
}

beforeEach(() => {
  mockState.canEdit = true
  mockState.spoolmanUrl = 'http://spoolman.local:7912'
  mockState.previewImport.mockReset().mockResolvedValue(samplePreview)
  mockState.confirmImport.mockReset().mockResolvedValue(sampleResult)
  mockState.listSpools.mockReset().mockResolvedValue([])
})

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

describe('Spools page Import from Spoolman button visibility', () => {
  const renderPage = async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    // Viewers do not start this query, but the shared cache may already contain its result.
    if (!mockState.canEdit) await client.fetchQuery({ queryKey: ['config'], queryFn: () => config.get() })
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <Spools />
        </MemoryRouter>
      </QueryClientProvider>,
    )
    await waitFor(() => expect(client.getQueryState(['config'])?.status).toBe('success'))
  }

  it('shows Import from Spoolman when URL is configured and user may edit spools', async () => {
    await renderPage()
    expect(await screen.findByRole('button', { name: /Import from Spoolman/i })).toBeInTheDocument()
  })

  it('hides Import from Spoolman when no Spoolman URL is configured', async () => {
    mockState.spoolmanUrl = null
    await renderPage()
    expect(screen.queryByRole('button', { name: /Import from Spoolman/i })).not.toBeInTheDocument()
  })

  it('hides Import from Spoolman for viewers without spools.edit', async () => {
    mockState.canEdit = false
    await renderPage()
    expect(screen.queryByRole('button', { name: /Import from Spoolman/i })).not.toBeInTheDocument()
  })
})

describe('SpoolmanImportModal flow', () => {
  it('previews, selects a subset, confirms with usage push notice, and shows result counts', async () => {
    const onImported = vi.fn()
    const onClose = vi.fn()
    render(<SpoolmanImportModal onClose={onClose} onImported={onImported} />)

    await screen.findByText(/#10 Prusament Jet Black/)
    expect(screen.queryByRole('heading', { name: 'Custom fields' })).toBeNull()
    expect(screen.getByText(/SPL-LINKED01/)).toBeInTheDocument()
    expect(screen.getByText(/1 spool linked in another organization/)).toBeInTheDocument()
    expect(screen.getByText(/Archived in Spoolman\./)).toBeInTheDocument()
    expect(screen.getByText(/Filaments to be created \(1\)/)).toBeInTheDocument()

    expect(screen.getByRole('columnheader', { name: 'Remaining now' })).toBeInTheDocument()
    // Deselect spool #11 so only #10 is imported.
    fireEvent.click(screen.getByLabelText('Select Spoolman spool 11'))
    fireEvent.click(screen.getByRole('button', { name: 'Continue (1)' }))

    expect(screen.getByText('ODIN will report print usage on these spools back to Spoolman.')).toBeInTheDocument()
    expect(screen.getByText('Remaining weights are read again when you import.')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Import spools' }))

    await screen.findByText('Spoolman import complete.')
    expect(mockState.confirmImport).toHaveBeenCalledWith({
      snapshot: 'snap-abc123',
      spool_ids: [10],
      include_archived: false,
    })
    expect(onImported).toHaveBeenCalledTimes(1)
    for (const [label, count] of [['Spools created', 3], ['Filaments created', 1], ['Already linked', 5], ['Skipped', 4]] as const) {
      expect(screen.getByText(label).previousElementSibling).toHaveTextContent(new RegExp(`^${count}$`))
    }
  })

  it.each([true, false])('shows field matches and confirms the chosen setting (%s)', async enabled => {
    mockState.previewImport.mockResolvedValueOnce({
      ...samplePreview,
      custom_fields: {
        spool: [{ spoolman_key: 'Grade', odin_key: 'grade', label: 'Quality', status: 'mapped', rows: 4, usable: 2, not_usable: 2 }],
        filament: [{ spoolman_key: 'Finish', odin_key: null, label: null, status: 'unmapped', rows: 1, usable: 0, not_usable: 0 }],
        truncated: true,
      },
    })
    render(<SpoolmanImportModal onClose={vi.fn()} onImported={vi.fn()} />)
    const checkbox = await screen.findByRole('checkbox', { name: 'Import custom field values' })
    expect(checkbox).toBeChecked()
    expect(screen.getByText('Grade → Quality, 2 values')).toBeInTheDocument()
    expect(screen.getByText("2 values do not fit the field's type and will be skipped.")).toBeInTheDocument()
    expect(screen.getByText('Finish — No custom field with this key. Add one in Settings, Custom fields, then preview again.')).toBeInTheDocument()
    expect(screen.getByText('Spools already linked are not changed.')).toBeInTheDocument()
    expect(screen.getByText(/first 100 field names/)).toBeInTheDocument()
    if (!enabled) fireEvent.click(checkbox)
    fireEvent.click(screen.getByRole('button', { name: 'Continue (2)' }))
    fireEvent.click(screen.getByRole('button', { name: 'Import spools' }))
    await screen.findByText('Spoolman import complete.')
    expect(mockState.confirmImport).toHaveBeenCalledWith(expect.objectContaining({ custom_fields: enabled }))
  })

  it('offers Preview again when confirm returns 409 snapshot mismatch', async () => {
    const conflict = Object.assign(new Error('Spoolman changed since the preview. Preview again.'), { status: 409 })
    mockState.confirmImport.mockRejectedValueOnce(conflict)
    render(<SpoolmanImportModal onClose={vi.fn()} onImported={vi.fn()} />)

    await screen.findByText(/#10 Prusament Jet Black/)
    fireEvent.click(screen.getByLabelText('Select Spoolman spool 10'))
    expect(screen.queryByText('Prusament Jet Black (PLA)')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Continue (1)' }))
    fireEvent.click(screen.getByRole('button', { name: 'Import spools' }))

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('Spoolman changed since the preview. Preview again.')

    const retry = screen.getByRole('button', { name: 'Preview again' })
    fireEvent.click(retry)
    await waitFor(() => expect(mockState.previewImport).toHaveBeenCalledTimes(2))
    expect(await screen.findByLabelText('Select Spoolman spool 10')).not.toBeChecked()
  })

  it('lists only filament creations needed by the selected spools', async () => {
    const second = { ...samplePreview.filaments_to_create[0], key: 'id:102', name: 'Second filament' }
    mockState.previewImport.mockResolvedValueOnce({
      ...samplePreview,
      new: [samplePreview.new[0], { ...samplePreview.new[1], filament_action: 'create', filament_create_key: second.key }],
      filaments_to_create: [...samplePreview.filaments_to_create, second],
    })
    render(<SpoolmanImportModal onClose={vi.fn()} onImported={vi.fn()} />)
    expect(await screen.findByText('Prusament Second filament (PLA)')).toBeInTheDocument()
    fireEvent.click(screen.getByLabelText('Select Spoolman spool 11'))
    expect(screen.getByText('Filaments to be created (1)')).toBeInTheDocument()
    expect(screen.getByText('Prusament Jet Black (PLA)')).toBeInTheDocument()
    expect(screen.queryByText('Prusament Second filament (PLA)')).not.toBeInTheDocument()
  })

  it('clears a failed archived preview and preserves choices on retry', async () => {
    render(<SpoolmanImportModal onClose={vi.fn()} onImported={vi.fn()} />)
    fireEvent.click(await screen.findByLabelText('Select Spoolman spool 10'))
    mockState.previewImport.mockRejectedValueOnce(new Error('Refresh failed'))
    fireEvent.click(screen.getByLabelText('Include archived spools'))
    await screen.findByText('Refresh failed')
    expect(screen.queryByRole('button', { name: /Continue/ })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Preview again' }))
    expect(await screen.findByLabelText('Select Spoolman spool 10')).not.toBeChecked()
    expect(screen.getByLabelText('Select Spoolman spool 11')).toBeChecked()
  })

  it('ignores an older response that arrives after the latest preview', async () => {
    let finish!: (data: SpoolmanImportPreview) => void
    mockState.previewImport.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    render(<StrictMode><SpoolmanImportModal onClose={vi.fn()} onImported={vi.fn()} /></StrictMode>)
    await screen.findByLabelText('Select Spoolman spool 10')
    await act(async () => finish({ ...samplePreview, new: [] }))
    expect(screen.getByLabelText('Select Spoolman spool 10')).toBeChecked()
  })
})

describe('UseSpoolModal B189 unknown remaining weight', () => {
  it('shows the weigh-first message and blocks submit when remaining weight is null', () => {
    const onUse = vi.fn()
    render(
      <UseSpoolModal
        spool={{
          id: 7,
          filament_brand: 'Synth',
          filament_name: 'PLA',
          remaining_weight_g: null,
          remaining_length_mm: null,
          can_use_by_length: true,
        }}
        onClose={vi.fn()}
        onUse={onUse}
      />,
    )

    expect(screen.getByRole('alert')).toHaveTextContent(
      'This spool has no known remaining weight. Weigh it first.',
    )
    expect(screen.getByRole('alert')).toHaveClass('text-[var(--brand-text-primary)]')
    expect(screen.getByText('Current: Not measured yet')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Record Usage' })).toBeDisabled()
    expect(onUse).not.toHaveBeenCalled()
  })
})
