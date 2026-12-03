import React from 'react'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { EditSpoolModal } from './SpoolEditModals'
import FindByTagModal from './FindByTagModal'
import CreateFromTag from './CreateFromTag'
import { scanWebNfcUid } from './webNfc'
import APITokenManager from '../auth/APITokenManager'
import { apiTokens, filaments, getEducationMode, spools as spoolsApi, spoolTags as spoolTagsApi } from '../../api'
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
  filaments: { list: vi.fn() },
  spoolTags: {
    createFromScan: vi.fn(),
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

function mount(node: React.ReactNode, queriesEnabled = false) {
  const client = new QueryClient({
    defaultOptions: { queries: { enabled: queriesEnabled, retry: false } },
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
  vi.clearAllMocks()
  vi.mocked(canDo).mockReturnValue(true)
  vi.mocked(getCurrentUser).mockReturnValue({ id: 1, username: 'Operator', role: 'operator' } as any)
  vi.mocked(useLicense).mockReturnValue({ hasFeature: () => true } as any)
  vi.mocked(getEducationMode).mockResolvedValue({ enabled: false } as any)
  vi.mocked(apiTokens.list).mockResolvedValue([])
  vi.mocked(spoolTagsApi.lastScan).mockResolvedValue(null)
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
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
    vi.mocked(spoolsApi.linkTag).mockResolvedValue({ uid: 'DEADBEEF', label: 'Bottom' })
    vi.mocked(spoolsApi.unlinkTag).mockResolvedValue({ success: true, uid: '04A1B2C3' })

    mount(<EditSpoolModal spool={sampleSpool} onClose={() => {}} onSave={() => {}} />)

    expect(screen.getByText('04A1B2C3')).toBeInTheDocument()
    expect(screen.getByText('Rim sticker')).toBeInTheDocument()
    // Web NFC absent -> button must not be rendered.
    expect(screen.queryByRole('button', { name: 'Scan with this phone' })).not.toBeInTheDocument()

    expect(spoolTagsApi.lastScan).not.toHaveBeenCalled()
    const picker = screen.getByRole('button', { name: 'Use the last scan from a reader' })
    fireEvent.click(picker)
    await screen.findByRole('option', { name: /bench-1/ })
    fireEvent.click(picker)
    fireEvent.click(picker)
    await screen.findByRole('option', { name: /bench-1/ })
    vi.mocked(spoolTagsApi.lastScan).mockResolvedValue({
      reader_id: 'bench-2', uid: 'AAAAAAAA', scanned_at: '2026-12-03T00:00:02Z', matched_spool_id: null,
      readers: [
        { reader_id: 'bench-2', uid: 'AAAAAAAA', scanned_at: '2026-12-03T00:00:02Z', matched_spool_id: null },
        { reader_id: 'bench-1', uid: 'DEADBEEF', scanned_at: '2026-12-03T00:00:01Z', matched_spool_id: null },
      ],
    })
    fireEvent.click(screen.getByRole('button', { name: 'Use last scan' }))
    await waitFor(() => expect(screen.getByLabelText('Tag UID')).toHaveValue('DEADBEEF'))
    expect(spoolTagsApi.lastScan).toHaveBeenCalledTimes(3)

    fireEvent.change(screen.getByLabelText('Label (optional)'), { target: { value: 'Bottom' } })
    fireEvent.click(screen.getByRole('button', { name: 'Link tag' }))

    await waitFor(() =>
      expect(spoolsApi.linkTag).toHaveBeenCalledWith(10, { uid: 'DEADBEEF', label: 'Bottom' }),
    )
    expect(await screen.findByText('DEADBEEF')).toBeInTheDocument()

    // Remove existing tag.
    fireEvent.click(screen.getAllByRole('button', { name: 'Remove' })[0])
    await waitFor(() => expect(screen.queryByText('Rim sticker')).not.toBeInTheDocument())
    expect(spoolsApi.unlinkTag).toHaveBeenCalledWith(10, '04A1B2C3')
    fireEvent.change(screen.getByLabelText('Remaining Weight (g)'), { target: { value: '700' } })
    expect(screen.queryByText('Rim sticker')).not.toBeInTheDocument()
  })

  it('keeps locally linked tags when a legacy spool form rerenders', async () => {
    vi.mocked(spoolsApi.linkTag).mockResolvedValue({ uid: 'DEADBEEF', label: null })
    mount(<EditSpoolModal spool={{ ...sampleSpool, tags: undefined }} onClose={() => {}} onSave={() => {}} />)
    fireEvent.change(screen.getByLabelText('Tag UID'), { target: { value: 'deadbeef' } })
    fireEvent.click(screen.getByRole('button', { name: 'Link tag' }))
    await screen.findByText('DEADBEEF')
    fireEvent.change(screen.getByLabelText('Remaining Weight (g)'), { target: { value: '650' } })
    expect(screen.getByText('DEADBEEF')).toBeInTheDocument()
  })

  it('shows phone NFC scan button only when NDEFReader is available in a secure context and never prompts before click', async () => {
    const scanSpy = vi.fn().mockResolvedValue(undefined)
    let readingHandler!: (e: { serialNumber: string }) => void
    const ctorSpy = vi.fn(function (this: any) {
      this.scan = scanSpy
      this.addEventListener = (type: string, fn: (e: any) => void) => {
        if (type === 'reading') readingHandler = fn
      }
    })
    vi.stubGlobal('isSecureContext', true)
    vi.stubGlobal('NDEFReader', ctorSpy)

    mount(<EditSpoolModal spool={sampleSpool} onClose={() => {}} onSave={() => {}} />)

    const scanBtn = screen.getByRole('button', { name: 'Scan with this phone' })
    expect(scanBtn).toBeInTheDocument()
    expect(ctorSpy).not.toHaveBeenCalled()
    expect(scanSpy).not.toHaveBeenCalled()

    fireEvent.click(scanBtn)
    await waitFor(() => expect(scanSpy).toHaveBeenCalledTimes(1))
    readingHandler({ serialNumber: '04:de:ad:be:ef' })
    await waitFor(() => expect(screen.getByLabelText('Tag UID')).toHaveValue('04:de:ad:be:ef'))
  })
})

describe('Web NFC reader lifetime', () => {
  function reader(scan = vi.fn().mockResolvedValue(undefined)) {
    const target = new EventTarget()
    const reading = vi.fn()
    vi.stubGlobal('isSecureContext', true)
    vi.stubGlobal('NDEFReader', class {
      scan = scan
      addEventListener(type: string, listener: EventListener, options: AddEventListenerOptions) {
        target.addEventListener(type, event => { reading(); listener(event) }, options)
      }
    })
    return { scan, reading, read: (uid: string) => target.dispatchEvent(Object.assign(new Event('reading'), { serialNumber: uid })) }
  }

  it('resolves the first UID and releases the listener before another reading', async () => {
    const nfc = reader()
    const uid = scanWebNfcUid()
    nfc.read('AABBCCDD')
    nfc.read('11223344')
    await expect(uid).resolves.toBe('AABBCCDD')
    expect(nfc.reading).toHaveBeenCalledTimes(1)
  })

  it('rejects cancellation and releases the reader', async () => {
    const controller = new AbortController()
    const nfc = reader()
    const uid = scanWebNfcUid(controller.signal)
    controller.abort()
    await expect(uid).rejects.toThrow('Tag scan cancelled.')
    nfc.read('11223344')
    expect(nfc.reading).not.toHaveBeenCalled()
  })

  it('releases reading listeners when scan permission is refused', async () => {
    const nfc = reader(vi.fn().mockRejectedValue(new Error('Permission denied')))
    await expect(scanWebNfcUid()).rejects.toThrow('Permission denied')
    nfc.read('11223344')
    expect(nfc.reading).not.toHaveBeenCalled()
  })
})

describe('FindByTagModal', () => {
  async function beginReaderRefresh() {
    const scan = { reader_id: 'bench', uid: '11223344', scanned_at: '2026-12-03T00:00:00Z', matched_spool_id: null }
    const other = { ...scan, reader_id: 'shelf', uid: '44332211' }
    let finishRefresh!: () => void
    vi.mocked(spoolTagsApi.lastScan).mockResolvedValueOnce({ ...scan, readers: [scan, other] })
      .mockImplementationOnce(() => new Promise(resolve => { finishRefresh = () => resolve(scan) }))
    mount(<FindByTagModal isOpen onClose={() => {}} spoolsList={[sampleSpool]} />)
    fireEvent.click(screen.getByRole('button', { name: 'Use the last scan from a reader' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Use last scan' }))
    expect(spoolTagsApi.lastScan).toHaveBeenCalledTimes(2)
    return finishRefresh
  }

  it('keeps the manual lookup result when a pending reader refresh finishes', async () => {
    vi.mocked(spoolsApi.lookupByTag).mockRejectedValue(Object.assign(new Error('Spool not found'), { status: 404 }))
    const finishRefresh = await beginReaderRefresh()
    fireEvent.change(screen.getByLabelText('Tag UID'), { target: { value: 'CAFEBABE' } })
    fireEvent.click(screen.getByRole('button', { name: 'Find spool' }))
    await screen.findByText('CAFEBABE')
    await act(async () => finishRefresh())
    expect(spoolsApi.lookupByTag).toHaveBeenCalledTimes(1)
    expect(screen.getByText('CAFEBABE')).toBeVisible()
    expect(screen.getByLabelText('Tag UID')).toHaveValue('CAFEBABE')
  })

  it('keeps a newer reader selection when the previous reader responds', async () => {
    const finishRefresh = await beginReaderRefresh()
    fireEvent.change(screen.getByRole('combobox', { name: 'Reader' }), { target: { value: 'shelf' } })
    await act(async () => finishRefresh())
    expect(screen.getByRole('combobox', { name: 'Reader' })).toHaveValue('shelf')
    expect(spoolsApi.lookupByTag).not.toHaveBeenCalled()
  })

  it('ignores a pending refresh after the picker closes and reopens', async () => {
    const finishRefresh = await beginReaderRefresh()
    const toggle = screen.getByRole('button', { name: 'Use the last scan from a reader' })
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(toggle)
    await screen.findByText('No reader scans in the last 60 seconds.')
    await act(async () => finishRefresh())
    expect(screen.getByText('No reader scans in the last 60 seconds.')).toBeVisible()
    expect(spoolsApi.lookupByTag).not.toHaveBeenCalled()
  })

  it('finds the fresh scan and opens the editor only on request', async () => {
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
      location_printer_id: 42,
      location_slot: 3,
      tags: [{ uid: '04A1B2C3', label: 'Rim sticker' }],
    })

    mount(<FindByTagModal isOpen onClose={() => {}} spoolsList={[sampleSpool]} onOpenSpool={onOpenSpool} />)

    expect(spoolTagsApi.lastScan).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Use the last scan from a reader' }))
    await screen.findByRole('option', { name: /shelf-1/ })
    vi.mocked(spoolTagsApi.lastScan).mockResolvedValue({
      reader_id: 'shelf-1', uid: '11223344', scanned_at: '2026-12-03T00:00:01Z', matched_spool_id: 10,
    })
    fireEvent.click(screen.getByRole('button', { name: 'Use last scan' }))
    expect(await screen.findByText('Prusament PLA Galaxy Black')).toBeVisible()
    expect(spoolsApi.lookupByTag).toHaveBeenCalledWith('11223344')
    expect(screen.getByText(/PLA · 800g remaining/)).toBeVisible()
    expect(screen.getByText('04A1B2C3 (Rim sticker)')).toBeVisible()
    expect(screen.getByText(/Printer 42, Slot 3/)).toBeVisible()
    expect(onOpenSpool).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Edit spool' }))
    expect(onOpenSpool).toHaveBeenCalledWith(sampleSpool)

    cleanup()
    vi.mocked(canDo).mockReturnValue(false)
    mount(<FindByTagModal isOpen onClose={() => {}} spoolsList={[sampleSpool]} onOpenSpool={onOpenSpool} />)
    fireEvent.change(screen.getByLabelText('Tag UID'), { target: { value: '11223344' } })
    fireEvent.click(screen.getByRole('button', { name: 'Find spool' }))
    expect(await screen.findByText('Prusament PLA Galaxy Black')).toBeVisible()
    expect(screen.queryByRole('button', { name: 'Edit spool' })).not.toBeInTheDocument()
  })

  it('shows a lookup error containing "not found" on HTTP 500', async () => {
    vi.mocked(spoolsApi.lookupByTag).mockRejectedValue(Object.assign(new Error('Service not found'), { status: 500 }))
    mount(<FindByTagModal isOpen onClose={() => {}} spoolsList={[sampleSpool]} />)
    fireEvent.change(screen.getByLabelText('Tag UID'), { target: { value: 'CAFEBABE' } })
    fireEvent.click(screen.getByRole('button', { name: 'Find spool' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Service not found')
    expect(screen.queryByRole('button', { name: 'Link this tag to a spool' })).not.toBeInTheDocument()
  })

  it('offers "Link this tag to a spool" for unknown tags when editor, and hides linking for viewers', async () => {
    vi.mocked(spoolsApi.lookupByTag).mockRejectedValue(Object.assign(new Error('Spool not found'), { status: 404 }))
    vi.mocked(spoolsApi.linkTag).mockResolvedValue({ uid: 'CAFEBABE', label: 'Bench' })

    mount(<FindByTagModal isOpen onClose={() => {}} spoolsList={[sampleSpool]} />)
    fireEvent.change(screen.getByLabelText('Tag UID'), { target: { value: 'ca:fe:ba:be' } })
    fireEvent.click(screen.getByRole('button', { name: 'Find spool' }))

    const linkOffer = await screen.findByRole('button', { name: 'Link this tag to a spool' })
    vi.mocked(spoolsApi.lookupByTag).mockRejectedValueOnce(new Error('Refresh failed'))
    fireEvent.click(linkOffer)
    fireEvent.click(screen.getByRole('button', { name: 'Link tag' }))
    await waitFor(() => expect(spoolsApi.linkTag).toHaveBeenCalledWith(10, { uid: 'ca:fe:ba:be', label: null }))
    expect(await screen.findByText(/Linked tag CAFEBABE/)).toHaveTextContent('Bench')
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()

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


describe('creating a spool from OpenPrintTag', () => {
  const tag = {
    brand: 'Prusament', name: 'PLA Galaxy Black', material: 'PLA', color_hex: '3D3E3D',
    remaining_weight_g: 700, net_weight_g: 1012, empty_spool_weight_g: 100, nozzle_temp_min_c: 205,
    diameter_assumed: true, diameter_mm: 1.75, ignored_values: 0,
  }
  const entry = { reader_id: 'Bench', uid: 'E0040108662F6FBC', scanned_at: '2026-12-03T12:00:00Z', matched_spool_id: null, tag }
  const libraryRow = { id: 'lib_12', name: 'PLA Galaxy Black', brand: 'prusament', material: 'PLA', empty_spool_weight_g: 250 }

  it('shows and submits the library tare when the tag has none', async () => {
    vi.mocked(filaments.list).mockResolvedValue([libraryRow] as any)
    const confirm = vi.fn()
    mount(<CreateFromTag tag={{ ...tag, empty_spool_weight_g: null }} busy={false} onConfirm={confirm} onCancel={() => {}} />, true)
    await waitFor(() => expect(screen.getByLabelText('Filament')).toHaveValue('lib_12'))
    expect(screen.getByLabelText('Empty spool weight (g, optional)')).toHaveValue(250)
    fireEvent.click(screen.getByRole('button', { name: 'Create spool' }))
    expect(confirm).toHaveBeenCalledWith(expect.objectContaining({ filament_id: 12, spool_weight_g: 250 }))
  })

  it('refills an untouched tare on selection and preserves an explicit clear', async () => {
    vi.mocked(filaments.list).mockResolvedValue([
      libraryRow, { ...libraryRow, id: 'lib_13', name: 'Blue', empty_spool_weight_g: 150 },
    ] as any)
    const confirm = vi.fn()
    mount(<CreateFromTag tag={{ ...tag, empty_spool_weight_g: null }} busy={false} onConfirm={confirm} onCancel={() => {}} />, true)
    const filament = screen.getByLabelText('Filament')
    const tare = screen.getByLabelText('Empty spool weight (g, optional)')
    await waitFor(() => expect(filament).toHaveValue('lib_12'))
    fireEvent.change(filament, { target: { value: 'lib_13' } })
    expect(tare).toHaveValue(150)
    fireEvent.change(tare, { target: { value: '' } })
    fireEvent.change(filament, { target: { value: 'lib_12' } })
    expect(tare).toHaveValue(null)
    fireEvent.click(screen.getByRole('button', { name: 'Create spool' }))
    expect(confirm).toHaveBeenCalledWith(expect.objectContaining({ filament_id: 12, spool_weight_g: null }))
  })

  it('sends null for every cleared weight and follows the confirmed full weight limit', async () => {
    vi.mocked(filaments.list).mockResolvedValue([libraryRow] as any)
    vi.mocked(spoolTagsApi.lastScan).mockResolvedValue(entry)
    vi.mocked(spoolsApi.lookupByTag).mockRejectedValue(Object.assign(new Error('unknown'), { status: 404 }))
    vi.mocked(spoolTagsApi.createFromScan).mockResolvedValue({ spool_id: 33, filament_id: 12, uid: entry.uid })
    mount(<FindByTagModal isOpen orgId={1} onClose={() => {}} spoolsList={[]} />, true)
    fireEvent.click(screen.getByRole('button', { name: 'Use the last scan from a reader' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Use last scan' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Create a spool from this tag' }))
    await waitFor(() => expect(screen.getByLabelText('Filament')).toHaveValue('lib_12'))
    const full = screen.getByLabelText('Full filament weight (g)')
    const remaining = screen.getByLabelText('Remaining filament weight (g)')
    expect(remaining).toHaveValue(700)
    fireEvent.change(full, { target: { value: '500' } })
    expect(remaining).toHaveAttribute('max', '500')
    for (const input of [full, remaining, screen.getByLabelText('Empty spool weight (g, optional)')]) {
      fireEvent.change(input, { target: { value: '' } })
    }
    expect(remaining).not.toHaveAttribute('max')
    fireEvent.click(screen.getByRole('button', { name: 'Create spool' }))
    expect(await screen.findByText(/Created spool #33/)).toBeVisible()
    expect(spoolTagsApi.createFromScan).toHaveBeenCalledWith({
      reader_id: 'Bench', expected_scanned_at: entry.scanned_at, org_id: 1,
      filament_id: 12, initial_weight_g: null, remaining_weight_g: null, spool_weight_g: null,
    })
  })

  it('offers only library rows even when an external row is an exact match', async () => {
    vi.mocked(filaments.list).mockResolvedValue([
      { ...libraryRow, id: 'spool_12' }, { ...libraryRow, id: 'spool_13', name: 'External' }, libraryRow,
    ] as any)
    mount(<CreateFromTag tag={tag} busy={false} onConfirm={vi.fn()} onCancel={() => {}} />, true)
    await screen.findByRole('option', { name: /prusament PLA Galaxy Black/ })
    expect(screen.getAllByRole<HTMLOptionElement>('option').map(option => option.value))
      .toEqual(['', 'lib_12', 'new'])
    expect(screen.getByLabelText('Filament')).toHaveValue('lib_12')
  })

  it('reviews the reader scan, selects the exact library match, and creates only on confirmation', async () => {
    vi.mocked(filaments.list).mockResolvedValue([libraryRow] as any)
    vi.mocked(spoolTagsApi.lastScan).mockResolvedValue(entry)
    vi.mocked(spoolsApi.lookupByTag).mockRejectedValue(Object.assign(new Error('unknown'), { status: 404 }))
    vi.mocked(spoolTagsApi.createFromScan).mockResolvedValue({ spool_id: 33, filament_id: 12, uid: entry.uid })
    mount(<FindByTagModal isOpen orgId={1} onClose={() => {}} spoolsList={[]} />, true)
    expect(spoolTagsApi.lastScan).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Use the last scan from a reader' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Use last scan' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Create a spool from this tag' }))
    expect(screen.getByRole('heading', { name: /Experimental/ })).toBeVisible()
    expect(screen.getByText('Diameter assumed 1.75 mm')).toBeVisible()
    expect(screen.getByText('Colour #3D3E3D')).toBeVisible()
    expect(screen.getByText('Minimum nozzle 205 °C')).toBeVisible()
    await waitFor(() => expect(screen.getByLabelText('Filament')).toHaveValue('lib_12'))
    expect(screen.getByLabelText('Full filament weight (g)')).toHaveValue(1012)
    expect(spoolTagsApi.createFromScan).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Create spool' }))
    expect(await screen.findByText(/Created spool #33/)).toBeVisible()
    expect(spoolTagsApi.createFromScan).toHaveBeenCalledWith({
      reader_id: 'Bench', expected_scanned_at: entry.scanned_at, org_id: 1, filament_id: 12,
      initial_weight_g: 1012, remaining_weight_g: 700, spool_weight_g: 100,
    })
  })

  it('uses only the MIME record bytes and confirms a new material and unknown weight', async () => {
    vi.mocked(filaments.list).mockResolvedValue([])
    const scan = { uid: entry.uid, known: false, matched_spool_id: null, spool: null,
      tag: { ...tag, material: null, remaining_weight_g: null } }
    vi.mocked(spoolTagsApi.scan).mockResolvedValue(scan)
    vi.mocked(spoolTagsApi.createFromScan).mockResolvedValue({ spool_id: 34, filament_id: 13, uid: entry.uid })
    const target = new EventTarget()
    vi.stubGlobal('isSecureContext', true)
    vi.stubGlobal('NDEFReader', class {
      scan = vi.fn().mockResolvedValue(undefined)
      addEventListener = target.addEventListener.bind(target)
    })
    mount(<FindByTagModal isOpen onClose={() => {}} spoolsList={[]} />, true)
    fireEvent.click(screen.getByRole('button', { name: 'Scan with this phone' }))
    await act(async () => {
      target.dispatchEvent(Object.assign(new Event('reading'), { serialNumber: entry.uid, message: { records: [
        { recordType: 'text' },
        { recordType: 'mime', mediaType: 'application/vnd.openprinttag', data: new DataView(Uint8Array.from([1, 5, 6, 2]).buffer, 1, 2) },
      ] } }))
    })
    const source = { uid: entry.uid, payload_b64: 'BQY=', format: 'openprinttag-ndef' }
    expect(spoolTagsApi.scan).toHaveBeenCalledWith(source)
    fireEvent.click(await screen.findByRole('button', { name: 'Create a spool from this tag' }))
    fireEvent.change(screen.getByLabelText('Filament'), { target: { value: 'new' } })
    fireEvent.change(screen.getByLabelText('Material'), { target: { value: 'PETG-CF' } })
    const remaining = screen.getByLabelText('Remaining filament weight (g)')
    expect(remaining).toHaveValue(null)
    fireEvent.change(remaining, { target: { value: '0' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create spool' }))
    await screen.findByText(/Created spool #34/)
    expect(spoolTagsApi.createFromScan).toHaveBeenCalledWith({ ...source, org_id: null, create_filament: true,
      material: 'PETG-CF', initial_weight_g: 1012, remaining_weight_g: 0, spool_weight_g: 100 })
  })
})
