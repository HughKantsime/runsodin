import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import SpoolmanImportModal from './SpoolmanImportModal'
import { UseSpoolModal } from './SpoolModals'
import Spools from '../../pages/inventory/Spools'
import type { SpoolmanImportPreview, SpoolmanImportResult } from '../../api'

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
  include_archived: false,
  totals: {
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
  created_spools: 1,
  created_filaments: 1,
  skipped: 1,
  linked: 1,
  linked_elsewhere: 1,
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
  const renderPage = () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    return render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <Spools />
        </MemoryRouter>
      </QueryClientProvider>,
    )
  }

  it('shows Import from Spoolman when URL is configured and user may edit spools', async () => {
    renderPage()
    expect(await screen.findByRole('button', { name: /Import from Spoolman/i })).toBeInTheDocument()
  })

  it('hides Import from Spoolman when no Spoolman URL is configured', async () => {
    mockState.spoolmanUrl = null
    renderPage()
    await waitFor(() => expect(mockState.listSpools).toHaveBeenCalled())
    expect(screen.queryByRole('button', { name: /Import from Spoolman/i })).not.toBeInTheDocument()
  })

  it('hides Import from Spoolman for viewers without spools.edit', async () => {
    mockState.canEdit = false
    renderPage()
    await waitFor(() => expect(mockState.listSpools).toHaveBeenCalled())
    expect(screen.queryByRole('button', { name: /Import from Spoolman/i })).not.toBeInTheDocument()
  })
})

describe('SpoolmanImportModal flow', () => {
  it('previews, selects a subset, confirms with usage push notice, and shows result counts', async () => {
    const onImported = vi.fn()
    const onClose = vi.fn()
    render(<SpoolmanImportModal onClose={onClose} onImported={onImported} />)

    await screen.findByText(/#10 Prusament Jet Black/)
    expect(screen.getByText(/SPL-LINKED01/)).toBeInTheDocument()
    expect(screen.getByText(/1 spool linked in another organization/)).toBeInTheDocument()
    expect(screen.getByText(/Archived in Spoolman\./)).toBeInTheDocument()
    expect(screen.getByText(/Filaments to be created \(1\)/)).toBeInTheDocument()

    // Deselect spool #11 so only #10 is imported.
    fireEvent.click(screen.getByLabelText('Select Spoolman spool 11'))
    fireEvent.click(screen.getByRole('button', { name: 'Continue (1)' }))

    expect(screen.getByText('ODIN will report usage on these spools back to Spoolman.')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Import spools' }))

    await screen.findByText('Spoolman import complete.')
    expect(mockState.confirmImport).toHaveBeenCalledWith({
      snapshot: 'snap-abc123',
      spool_ids: [10],
      include_archived: false,
    })
    expect(onImported).toHaveBeenCalledTimes(1)
    expect(screen.getByText('Spools created')).toBeInTheDocument()
    expect(screen.getByText('Filaments created')).toBeInTheDocument()
  })

  it('offers Preview again when confirm returns 409 snapshot mismatch', async () => {
    const conflict = Object.assign(new Error('Spoolman changed since the preview. Preview again.'), { status: 409 })
    mockState.confirmImport.mockRejectedValueOnce(conflict)
    render(<SpoolmanImportModal onClose={vi.fn()} onImported={vi.fn()} />)

    await screen.findByText(/#10 Prusament Jet Black/)
    fireEvent.click(screen.getByRole('button', { name: 'Continue (2)' }))
    fireEvent.click(screen.getByRole('button', { name: 'Import spools' }))

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('Spoolman changed since the preview. Preview again.')

    const retry = screen.getByRole('button', { name: 'Preview again' })
    fireEvent.click(retry)
    await waitFor(() => expect(mockState.previewImport).toHaveBeenCalledTimes(2))
    await screen.findByText(/#10 Prusament Jet Black/)
  })

  it('holds phone width with responsive grid and horizontal scroll wrapper', async () => {
    const matchMedia = vi.fn().mockImplementation((query: string) => ({
      matches: query.includes('639px'),
      media: query,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
    }))
    vi.stubGlobal('matchMedia', matchMedia)
    try {
      render(<SpoolmanImportModal onClose={vi.fn()} onImported={vi.fn()} />)
      await screen.findByText(/#10 Prusament Jet Black/)
      const dialog = screen.getByRole('dialog')
      expect(dialog.querySelector('.grid-cols-2')).not.toBeNull()
      expect(dialog.querySelector('.overflow-x-auto')).not.toBeNull()
    } finally {
      vi.unstubAllGlobals()
    }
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
    expect(screen.getByText('Current: Not measured yet')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Record Usage' })).toBeDisabled()
    expect(onUse).not.toHaveBeenCalled()
  })
})
