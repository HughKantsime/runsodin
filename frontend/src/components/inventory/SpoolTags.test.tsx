import React from 'react'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { EditSpoolModal } from './SpoolEditModals'
import FindByTagModal from './FindByTagModal'
import APITokenManager from '../auth/APITokenManager'
import { apiTokens, getEducationMode, spools as spoolsApi, spoolTags as spoolTagsApi } from '../../api'
import { canDo, getCurrentUser } from '../../permissions'
import { useLicense } from '../../LicenseContext'

vi.mock('../../permissions', () => ({
  canDo: vi.fn(),
  getCurrentUser: vi.fn(),
}))
vi.mock('../../LicenseContext', () => ({
  useLicense: vi.fn(),
}))
vi.mock('../../api', () => ({
  getEducationMode: vi.fn(),
  apiTokens: { list: vi.fn(), create: vi.fn(), revoke: vi.fn(), squareSetup: vi.fn() },
  spools: {
    listTags: vi.fn(),
    linkTag: vi.fn(),
    unlinkTag: vi.fn(),
    lookupByTag: vi.fn(),
  },
  spoolTags: {
    lastScan: vi.fn(),
    scan: vi.fn(),
  },
  customFields: {
    list: vi.fn().mockResolvedValue([]),
  },
  config: {
    get: vi.fn().mockResolvedValue({}),
  },
}))

function mount(node: React.ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { enabled: false, retry: false } },
  })
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>)
}

const sampleSpool = {
  id: 10,
  org_id: 1,
  filament_id: 1,
  qr_code: 'SPL-0010',
  filament_brand: 'Prusament',
  filament_name: 'PLA Galaxy Black',
  filament_material: 'PLA',
  filament_color_hex: '3D3E3D',
  initial_weight_g: 1000,
  remaining_weight_g: 800,
  spool_weight_g: 250,
  low_stock_threshold_g: 50,
  status: 'active',
  org_write_allowed: true,
  tags: [{ uid: '04A1B2C3', label: 'Rim sticker' }],
} as any

beforeEach(() => {
  vi.resetAllMocks()
  vi.mocked(canDo).mockReturnValue(true)
  vi.mocked(getCurrentUser).mockReturnValue({ id: 1, username: 'Operator', role: 'operator' } as any)
  vi.mocked(useLicense).mockReturnValue({ hasFeature: () => true } as any)
  vi.mocked(getEducationMode).mockResolvedValue({ enabled: false } as any)
  vi.mocked(apiTokens.list).mockResolvedValue([])
  vi.mocked(spoolTagsApi.lastScan).mockResolvedValue(null)
})

afterEach(() => {
  cleanup()
  delete (window as any).NDEFReader
  vi.restoreAllMocks()
})

describe('SpoolTagsSection in EditSpoolModal', () => {
  it('lists tags, links a typed UID, removes a tag, and picks from last reader scan', async () => {
    vi.mocked(spoolTagsApi.lastScan).mockResolvedValue({
      reader_id: 'bench-1',
      uid: 'E0040108662F6FBC',
      scanned_at: '2026-12-03T00:00:00Z',
      matched_spool_id: null,
      readers: [
        { reader_id: 'bench-1', uid: 'E0040108662F6FBC', scanned_at: '2026-12-03T00:00:00Z', matched_spool_id: null },
      ],
    })
    vi.mocked(spoolsApi.linkTag).mockResolvedValue({ uid: 'E0040108662F6FBC', label: 'Bottom' })
    vi.mocked(spoolsApi.unlinkTag).mockResolvedValue({ success: true, uid: '04A1B2C3' })

    mount(<EditSpoolModal spool={sampleSpool} onClose={() => {}} onSave={() => {}} />)

    expect(screen.getByText('04A1B2C3')).toBeInTheDocument()
    expect(screen.getByText('Rim sticker')).toBeInTheDocument()
    // Web NFC absent -> button must not be rendered.
    expect(screen.queryByRole('button', { name: 'Scan with this phone' })).not.toBeInTheDocument()

    // Reader picker appears and fills UID.
    await screen.findByRole('button', { name: 'Use last scan' })
    fireEvent.click(screen.getByRole('button', { name: 'Use last scan' }))
    expect(screen.getByLabelText('Tag UID')).toHaveValue('E0040108662F6FBC')

    fireEvent.change(screen.getByLabelText('Label (optional)'), { target: { value: 'Bottom' } })
    fireEvent.click(screen.getByRole('button', { name: 'Link tag' }))

    await waitFor(() =>
      expect(spoolsApi.linkTag).toHaveBeenCalledWith(10, { uid: 'E0040108662F6FBC', label: 'Bottom' }),
    )
    expect(await screen.findByText('E0040108662F6FBC')).toBeInTheDocument()

    // Remove existing tag.
    fireEvent.click(screen.getAllByRole('button', { name: 'Remove' })[0])
    await waitFor(() => expect(spoolsApi.unlinkTag).toHaveBeenCalledWith(10, '04A1B2C3'))
  })

  it('shows phone NFC scan button only when NDEFReader is available in a secure context and never prompts before click', async () => {
    const scanSpy = vi.fn().mockResolvedValue(undefined)
    let readingHandler: ((e: any) => void) | null = null
    const ctorSpy = vi.fn(function (this: any) {
      this.scan = scanSpy
      this.addEventListener = (type: string, fn: (e: any) => void) => {
        if (type === 'reading') readingHandler = fn
      }
    })
    Object.defineProperty(window, 'isSecureContext', { value: true, configurable: true })
    ;(window as any).NDEFReader = ctorSpy

    mount(<EditSpoolModal spool={sampleSpool} onClose={() => {}} onSave={() => {}} />)

    const scanBtn = screen.getByRole('button', { name: 'Scan with this phone' })
    expect(scanBtn).toBeInTheDocument()
    expect(ctorSpy).not.toHaveBeenCalled()
    expect(scanSpy).not.toHaveBeenCalled()

    fireEvent.click(scanBtn)
    await waitFor(() => expect(scanSpy).toHaveBeenCalledTimes(1))
    readingHandler?.({ serialNumber: '04:de:ad:be:ef' })
    await waitFor(() => expect(screen.getByLabelText('Tag UID')).toHaveValue('04:de:ad:be:ef'))
  })
})

describe('FindByTagModal', () => {
  it('finds a matching spool from a reader last scan and opens it', async () => {
    const onOpenSpool = vi.fn()
    vi.mocked(spoolTagsApi.lastScan).mockResolvedValue({
      reader_id: 'shelf-1',
      uid: '04A1B2C3',
      scanned_at: '2026-12-03T00:00:00Z',
      matched_spool_id: 10,
      readers: [
        { reader_id: 'shelf-1', uid: '04A1B2C3', scanned_at: '2026-12-03T00:00:00Z', matched_spool_id: 10 },
      ],
    })
    vi.mocked(spoolsApi.lookupByTag).mockResolvedValue({
      id: 10,
      qr_code: 'SPL-0010',
      brand: 'Prusament',
      name: 'PLA Galaxy Black',
      material: 'PLA',
      color_hex: '3D3E3D',
      remaining_weight: 800,
      initial_weight: 1000,
      remaining_length_mm: null,
      used_length_mm: null,
      can_use_by_length: false,
      location_printer_id: null,
      location_slot: null,
      tags: [{ uid: '04A1B2C3', label: 'Rim sticker' }],
    })

    mount(<FindByTagModal isOpen onClose={() => {}} spoolsList={[sampleSpool]} onOpenSpool={onOpenSpool} />)

    fireEvent.click(await screen.findByRole('button', { name: 'Look up last scan' }))
    await waitFor(() => expect(spoolsApi.lookupByTag).toHaveBeenCalledWith('04A1B2C3'))
    expect(onOpenSpool).toHaveBeenCalledWith(sampleSpool)
  })

  it('offers "Link this tag to a spool" for unknown tags when editor, and hides linking for viewers', async () => {
    vi.mocked(spoolsApi.lookupByTag).mockRejectedValue(Object.assign(new Error('Spool not found'), { status: 404 }))
    vi.mocked(spoolsApi.linkTag).mockResolvedValue({ uid: 'CAFEBABE', label: null })

    mount(<FindByTagModal isOpen onClose={() => {}} spoolsList={[sampleSpool]} />)
    fireEvent.change(screen.getByLabelText('Tag UID'), { target: { value: 'CAFEBABE' } })
    fireEvent.click(screen.getByRole('button', { name: 'Find spool' }))

    const linkOffer = await screen.findByRole('button', { name: 'Link this tag to a spool' })
    fireEvent.click(linkOffer)
    fireEvent.click(screen.getByRole('button', { name: 'Link tag' }))
    await waitFor(() => expect(spoolsApi.linkTag).toHaveBeenCalledWith(10, { uid: 'CAFEBABE', label: null }))

    cleanup()
    vi.mocked(canDo).mockReturnValue(false)
    mount(<FindByTagModal isOpen onClose={() => {}} spoolsList={[sampleSpool]} />)
    fireEvent.change(screen.getByLabelText('Tag UID'), { target: { value: 'CAFEBABE' } })
    fireEvent.click(screen.getByRole('button', { name: 'Find spool' }))
    await screen.findByText(/No spool is linked to tag/)
    expect(screen.queryByRole('button', { name: 'Link this tag to a spool' })).not.toBeInTheDocument()
  })
})

describe('APITokenManager write:tag_scan scope', () => {
  it('shows write:tag_scan with plain description for operators/admins and hides it for viewers', async () => {
    vi.mocked(apiTokens.create).mockResolvedValue({ token: 'odin_test' } as any)
    vi.mocked(getCurrentUser).mockReturnValue({ username: 'Operator', role: 'operator' } as any)

    render(<APITokenManager />)
    fireEvent.click(await screen.findByText('New Token'))
    const scopeBtn = screen.getByRole('button', { name: /Lets a tag reader report scans\. Nothing else\./ })
    expect(scopeBtn).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Token name'), { target: { value: 'Bench reader' } })
    fireEvent.click(scopeBtn)
    fireEvent.click(screen.getByText('Create Token'))
    await waitFor(() =>
      expect(apiTokens.create).toHaveBeenCalledWith({ name: 'Bench reader', scopes: ['write:tag_scan'], expires_days: null }),
    )

    cleanup()
    vi.mocked(getCurrentUser).mockReturnValue({ username: 'Viewer', role: 'viewer' } as any)
    render(<APITokenManager />)
    fireEvent.click(await screen.findByText('New Token'))
    expect(screen.queryByRole('button', { name: /Lets a tag reader report scans/ })).not.toBeInTheDocument()
  })
})
