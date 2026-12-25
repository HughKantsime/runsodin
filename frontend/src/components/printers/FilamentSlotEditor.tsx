import { requestMessage } from '../../i18n/requestError'
import { useTranslation } from '../../contexts/I18nContext'
import PrinterGramReading from '../inventory/PrinterGramReading'
import { classicSlotAppearance, materialLabel, nozzleLabel, unassignedTray } from '../../utils/shared'
import PageState from '../ui/PageState'
import { useFoundry } from '../../hooks/themePreferences'
import SlotTile from '../foundry/SlotTile'
import { useContext, useEffect, useRef, useState } from 'react'
import { QueryClientContext } from '@tanstack/react-query'
import { createPortal } from 'react-dom'
import toast from 'react-hot-toast'
import { Search } from 'lucide-react'
import { printers } from '../../api'
import { filaments as catalogueApi } from '../../api/inventory'
import { canDo, getCurrentUser } from '../../permissions'
import SlotLabel, { RunoutLabels } from './SlotLabel'
import { SpoolRing, Button } from '../ui'
import { sealedSpoolLabel, useSealedSlotMatches } from '../../hooks/useSealedSlotMatches'
import type { SealedSlotMatch } from '../../api/printers'
import TrayIdentityConfirm from './TrayIdentityConfirm'

// TODO: type these properly when the filament/spool API types are finalized
interface FilamentSlotLike {
  reported_by_printer?: boolean
  id: number
  slot_number: number
  color_hex: string | null
  material_type: string | null
  type?: string
  printer_reading?: import('../../types/inventory').PrinterTrayReading
  remaining: number | null
  assigned_spool_id: number | null
  spool_confirmed: boolean | null
  [key: string]: any
}

interface FilamentOption {
  id: string | number
  brand: string
  name: string
  display_name: string
  color_hex: string | null
  material: string
  source: string
  remaining_weight?: number
  [key: string]: any
}

interface SpoolOption {
  id: number
  filament_brand: string | null
  filament_name: string | null
  filament_color_hex: string | null
  filament_material: string | null
  remaining_weight_g: number
  initial_weight_g: number
  is_low_stock?: boolean | null
  [key: string]: any
}

interface SlotUpdateData {
  do_not_feed?: boolean
  do_not_feed_note?: string | null
  color?: string | null
  color_hex?: string | null
  filament_type?: string
  assigned_spool_id?: number
  spoolman_spool_id?: number | null
}

interface FilamentSlotEditorProps {
  slot: FilamentSlotLike
  allFilaments: FilamentOption[] | null
  spools: SpoolOption[] | null
  printerId: number
  rack?: boolean
  apiType?: string | null
  onSave: (data: SlotUpdateData) => void
}

export default function FilamentSlotEditor({ slot, allFilaments, spools, printerId, apiType, rack, onSave }: FilamentSlotEditorProps) {
  const { t, formatLocale } = useTranslation()
  const queryClient = useContext(QueryClientContext)
  const unassigned = unassignedTray(slot)
  const [earlier, setEarlier] = useState<{
    count: number; grams: number | null; confirm: (charge: boolean) => Promise<void>
  } | null>(null)
  const foundry = useFoundry()
  const [isEditing, setIsEditing] = useState(false)
  const [search, setSearch] = useState('')
  const [catalogueError, setCatalogueError] = useState('')
  const [choosing, setChoosing] = useState(false)
  const pendingCount = useRef<symbol | null>(null)
  useEffect(() => () => { pendingCount.current = null }, [])
  const [feedNote, setFeedNote] = useState(slot.do_not_feed_note || '')
  const [confirmFeed, setConfirmFeed] = useState(false)
  const admin = getCurrentUser()?.role === 'admin'
  const changeFeed = () => {
    onSave({ do_not_feed: !slot.do_not_feed, do_not_feed_note: feedNote.trim() || null })
    setConfirmFeed(false)
    setIsEditing(false)
  }
  const dismiss = () => {
    if (choosing && !pendingCount.current) return
    pendingCount.current = null
    setChoosing(false)
    if (earlier) return setEarlier(null)
    setCatalogueError('')
    setIsEditing(false)
    setSearch('')
  }
  useEffect(() => {
    if (!isEditing) return
    const close = (event: KeyboardEvent) => {
      if (event.key === 'Escape') dismiss()
    }
    document.addEventListener('keydown', close)
    return () => document.removeEventListener('keydown', close)
  }, [isEditing, choosing, earlier])
  const filteredFilaments = allFilaments?.filter(f =>
    [f.display_name, f.brand, f.name, f.catalogue_type, f.color_hex].some(value =>
      String(value || '').toLowerCase().includes(search.toLowerCase()))
  ) || []

  const spoolmanFilaments = filteredFilaments.filter(f => f.source === 'spoolman')
  const libraryFilaments = filteredFilaments.filter(f => f.source === 'library')

  const sealed = useSealedSlotMatches(printerId, slot.slot_number, isEditing && !slot.spool_change_pending,
    `${slot.observed_state || ''}/${slot.material_type || slot.filament_type}/${slot.color_hex}`)
  const visibleSealed = sealed.filter(s => sealedSpoolLabel(s).toLowerCase().includes(search.toLowerCase()))
  const sealedIds = new Set(sealed.map(s => s.id))
  const filteredSpools = (spools?.filter(s =>
    !sealedIds.has(s.id) && (s.filament_brand?.toLowerCase().includes(search.toLowerCase()) ||
    s.filament_name?.toLowerCase().includes(search.toLowerCase()))
  ).sort((a, b) => {
    if (a.id === slot.assigned_spool_id) return -1;
    if (b.id === slot.assigned_spool_id) return 1;
    return 0;
  })) || []

  const handleSelectSpool = async (spool: SpoolOption | SealedSlotMatch) => {
    if (slot.spool_change_pending || choosing) return
    // Polling may replace the slot while the question is open.
    const observed = slot.observed_state
    const number = slot.slot_number
    const failed = (error: unknown) => {
      setCatalogueError(error instanceof Error && requestMessage(error, t) || t('slot.save_failed'))
      setChoosing(false)
      setEarlier(null)
    }
    const assign = async (chargeCount = 0) => {
      setChoosing(true)
      try {
        const result = chargeCount
          ? await printers.assignSlotSpool(printerId, number, spool.id, observed)
          : await printers.assignSlotSpool(printerId, number, spool.id)
        onSave({
          color: `${spool.filament_brand} ${spool.filament_name}`,
          color_hex: spool.filament_color_hex,
          filament_type: spool.filament_material || undefined,
          assigned_spool_id: spool.id
        })
        setEarlier(null)
        setIsEditing(false)
        setChoosing(false)
        setSearch('')
        if (chargeCount) {
          for (const key of ['archives', 'archive-accounting-summary', 'settlement-queue', 'settlement-spools', 'spools']) {
            void queryClient?.invalidateQueries({ queryKey: [key] })
          }
          const charged = result.charged_archive_ids?.length ?? 0
          const count = Math.max(chargeCount, result.offered_archive_ids?.length ?? 0)
          if (charged < count) toast(t('slot.partial_charge', { charged, count }))
        }
      } catch (error) {
        failed(error)
      }
    }
    setChoosing(true)
    setCatalogueError('')
    if (slot.assigned_spool_id == null && observed) {
      // A dismissed picker may reopen and start another count before this one returns.
      const request = Symbol()
      pendingCount.current = request
      try {
        const result = await printers.unchargedPrints(printerId, number)
        if (pendingCount.current !== request) return
        if (result.count > 0 && result.observed_state === observed) {
          setEarlier({ count: result.count, grams: result.grams, confirm: charge => assign(charge ? result.count : 0) })
          setChoosing(false)
          return
        }
      } catch (error) {
        if (pendingCount.current === request) failed(error)
        return
      } finally {
        if (pendingCount.current === request) pendingCount.current = null
      }
    }
    await assign()
  }

  const handleSelect = (filament: FilamentOption) => {
    if (slot.spool_change_pending) return
    onSave({
      color: `${filament.brand} ${filament.name}`,
      color_hex: filament.color_hex,
      filament_type: filament.material,
      spoolman_spool_id: filament.source === 'spoolman' ? parseInt(String(filament.id).replace('spool_', '')) : null
    })
    setIsEditing(false)
    setSearch('')
  }

  const handleClear = () => {
    if (slot.spool_change_pending) return
    onSave({ filament_type: 'empty', color: null, color_hex: null, spoolman_spool_id: null })
    setIsEditing(false)
  }

  const appearance = classicSlotAppearance(slot, t)
  const material = appearance.name
  const label = rack ? (slot.slot_number <= 9 ? t('slot.position', { number: slot.slot_number }) : t('slot.name', { number: slot.slot_number })) : undefined
  const type = materialLabel(slot.material_type || slot.filament_type)
  const showType = rack && type !== 'Empty' && !material.toLowerCase().includes(type.toLowerCase())

  const preset = slot.preset ? t('card.preset', { name: slot.preset.replace(/^preset:\s*/i, '') }) : null

  return (
    <>
      {foundry ? <button type="button" className="f-slot-button" data-testid="filament-slot"
        disabled={(slot.spool_change_pending && !admin) || !canDo('printers.slots')}
        onPointerDown={event => event.stopPropagation()}
        onClick={event => { event.stopPropagation(); setConfirmFeed(false); setFeedNote(slot.do_not_feed_note || ''); setIsEditing(true) }}>
        <SlotTile expandable={false} slot={slot} apiType={apiType} label={label} />
        {slot.externally_fed && <SlotLabel text={t('slot.external')} />}
        {showType && !slot.catalogue_name && <SlotLabel text={type} />}
      </button> : (      <div
        data-testid="filament-slot"
        className="bg-[var(--brand-input-bg)] rounded-md p-2 overflow-hidden cursor-pointer hover:brightness-110 transition-all min-w-0 text-center flex flex-col items-center gap-1"
        onPointerDown={event => event.stopPropagation()}
        onDragStart={event => { event.preventDefault(); event.stopPropagation() }}
        onClick={(event) => { event.stopPropagation(); if ((!slot.spool_change_pending || admin) && (typeof canDo === 'function' ? canDo('printers.slots') : true)) { setConfirmFeed(false); setFeedNote(slot.do_not_feed_note || ''); setIsEditing(true) } }}
      >
        {slot.device_status === 'runout' ? <RunoutLabels slot={slot} /> : <>
        <SpoolRing
          color={appearance.color}
          material=""
          level={slot.remaining}
          empty={appearance.empty}
          size={20}
        />
        {label && <SlotLabel text={label} />}
        <SlotLabel text={material} />
        {slot.reported_by_printer === false && <span className="text-xs [overflow-wrap:anywhere]">{t('slot.missing')}</span>}
        {slot.nozzle && <SlotLabel text={nozzleLabel(slot.nozzle, t)} />}
        {slot.externally_fed && <SlotLabel text={t('slot.external')} />}
        {showType && <SlotLabel text={type} />}
        {!!slot.catalogue_choices?.length && <SlotLabel text={t('slot.choose')} />}
        {slot.do_not_feed && <span title={slot.do_not_feed_note || t('slot.blocked')} className="text-xs font-semibold text-[var(--brand-text-primary)] border border-[var(--brand-border)] bg-[var(--brand-card-bg)] rounded px-1 break-words">{t('slot.blocked')}</span>}
        {preset && <SlotLabel text={preset} singleLine />}
        {slot.printer_reading && <SlotLabel text={slot.remaining_weight == null ? t('slot.balance_unknown') : t('slot.shows', { grams: Math.round(slot.remaining_weight) })} />}
        <PrinterGramReading reading={slot.printer_reading} balance={slot.remaining_weight} />
        {!slot.printer_reading && slot.remaining == null && <SlotLabel text={unassigned ? t('slot.unassigned') : t('slot.remaining_unknown')} />}
        </>}
      </div>
)}
      {slot.spool_change_pending && slot.observed_state && <TrayIdentityConfirm
        printerId={printerId} slot={slot.slot_number} observedState={slot.observed_state}
        boundSpool={slot.assigned_spool_id} spools={spools || []} filaments={allFilaments || []}
        onConfirmed={() => onSave({})} />}
      {isEditing && createPortal(
        <div onClick={e => e.stopPropagation()} onPointerDown={e => e.stopPropagation()} onPointerUp={e => e.stopPropagation()} onPointerMove={e => e.stopPropagation()} onDragEnd={e => e.stopPropagation()} onDrop={e => e.stopPropagation()} onDragStart={e => { e.preventDefault(); e.stopPropagation() }} onDrag={e => e.stopPropagation()} className="fixed inset-0 z-50 flex items-end sm:items-center justify-center" role="dialog" aria-modal="true" aria-label={earlier ? t('slot.charge_title') : t('slot.dialog', { number: slot.slot_number })}>
          <div
            className="absolute inset-0 bg-black/50"
            onClick={dismiss}
          />
          <div className="relative bg-[var(--brand-card-bg)] rounded-t-xl sm:rounded-md p-4 w-full sm:w-80 shadow-xl border border-[var(--brand-border)] max-h-[80vh] flex flex-col max-sm:h-full max-sm:max-h-none max-sm:rounded-none">
            {earlier ? <div className="space-y-3 overflow-y-auto text-sm text-[var(--brand-text-primary)]">
              <h2 className="font-medium">{t('slot.charge_title')}</h2>
              <p>{t('slot.earlier_prints', { count: earlier.count, estimate: earlier.grams == null ? '' :
                t('slot.earlier_estimate', { grams: earlier.grams.toLocaleString(formatLocale) }) })}</p>
              <div data-modal-footer className="flex flex-col gap-2">
                <Button disabled={choosing} onClick={() => earlier.confirm(true)}>{t('slot.charge')}</Button>
                <Button autoFocus variant="secondary" disabled={choosing} onClick={() => earlier.confirm(false)}>{t('slot.leave')}</Button>
                <Button variant="secondary" disabled={choosing} onClick={dismiss}>{t('common.cancel')}</Button>
              </div>
            </div> : <>
            <div className="text-sm font-medium text-[var(--brand-text-primary)] mb-3">
              {t('slot.select', { number: slot.slot_number })}
              {unassigned && <p className="mt-1 font-normal">{t('slot.unassigned_hint')}</p>}
            </div>
            {slot.reported_by_printer === false && <span className="text-xs [overflow-wrap:anywhere]">{t('slot.missing')}</span>}
            {admin && <div className="mb-3 space-y-2 text-sm text-[var(--brand-text-primary)]">
              <label className="block">{t('slot.note')}
                <input aria-label={t('slot.note')} maxLength={200} value={feedNote} onChange={e => setFeedNote(e.target.value)}
                  className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-border)] rounded-md p-2" />
              </label>
              <Button variant="secondary" role="switch" aria-checked={!!slot.do_not_feed} aria-label={t('slot.blocked')} onClick={() => setConfirmFeed(true)}>{slot.do_not_feed ? t('slot.allow') : t('slot.blocked')}</Button>
              {confirmFeed && <div role="group" aria-label={t('slot.restriction')} className="space-y-2">
                <p>{slot.do_not_feed ? t('slot.safe') : t('slot.prevent')}</p>
                <Button onClick={changeFeed}>{slot.do_not_feed ? t('slot.confirm_allow') : t('slot.confirm_block')}</Button>
                <Button variant="secondary" onClick={() => setConfirmFeed(false)}>{t('slot.keep')}</Button>
              </div>}
            </div>}
            {catalogueError && <p role="alert">{catalogueError}</p>}
            {!!slot.catalogue_choices?.length && <div className="mb-3 space-y-2">
              <p>{t('slot.multiple')}</p>
              {!slot.assigned_spool_id && <p>{t('slot.assign')}</p>}
              {slot.catalogue_choices.map((choice: { id: number; name: string }) => <Button key={choice.id} disabled={!slot.assigned_spool_id || slot.spool_change_pending || choosing} onClick={async () => {
                setChoosing(true); setCatalogueError('')
                try { await catalogueApi.chooseSlot(printerId, slot.slot_number, slot.assigned_spool_id!, choice.id); onSave({}); setIsEditing(false) }
                catch (error: any) { setCatalogueError(requestMessage(error, t) || t('slot.save_failed')) }
                finally { setChoosing(false) }
              }}>{choice.name}</Button>)}
            </div>}
            {!slot.spool_change_pending && <>
            <div className="relative mb-3">
              <Search size={14} className="absolute left-2 top-1/2 -translate-y-1/2 text-[var(--brand-text-muted)]" />
              <input
                type="text"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder={t('slot.search')}
                className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-border)] rounded-md pl-8 pr-3 py-2 text-sm"
                autoFocus
              />
            </div>
            <div inert={choosing} className="flex-1 overflow-y-auto space-y-1 max-h-96 max-sm:max-h-none max-sm:min-h-0">
              {visibleSealed.length > 0 && <>
                <h3 className="text-xs font-medium px-1 py-1">{t('slot.sealed')}</h3>
                {visibleSealed.map(s => <button type="button" key={s.id} onClick={() => handleSelectSpool(s)}
                  className="w-full px-2 py-2 hover:bg-[var(--brand-input-bg)] rounded-md text-left text-sm">
                  {sealedSpoolLabel(s)}
                </button>)}
              </>}
              {filteredSpools.length > 0 && (
                <>
                  <div className="text-xs text-green-400 font-medium px-1 py-1">{t('slot.tracked')}</div>
                  {filteredSpools.map(s => (
                    <button
                      key={s.id}
                      onClick={() => handleSelectSpool(s)}
                      className="w-full flex items-center gap-2 px-2 py-2 hover:bg-[var(--brand-input-bg)] rounded-md text-left text-sm"
                    >
                      {foundry ? <SlotTile expandable={false} showState={false} label={t('slot.spool', { id: s.id })} slot={{ slot_number: slot.slot_number, color: `${s.filament_brand || ''} ${s.filament_name || ''}`, material_type: s.filament_material, color_hex: s.filament_color_hex, remaining_weight: s.remaining_weight_g }} /> : <>                      <SpoolRing
                        color={s.filament_color_hex ? `#${s.filament_color_hex}` : '#666'}
                        level={s.remaining_weight_g != null ? Math.min(100, Math.round((s.remaining_weight_g / (s.initial_weight_g || 1000)) * 100)) : 100}
                        lowStock={s.is_low_stock ?? undefined}
                        size={20}
                      />
                      <span className="truncate flex-1">{s.filament_brand} {s.filament_name}</span>
                      <span className="text-xs text-[var(--brand-text-secondary)]">{Math.round(s.remaining_weight_g)}g</span>
</>}
                    </button>
                  ))}
                </>
              )}
              {spoolmanFilaments.length > 0 && (
                <>
                  <div className="text-xs text-[var(--brand-primary)] font-medium px-1 py-1">{t('slot.spoolman')}</div>
                  {spoolmanFilaments.slice(0, 15).map(f => (
                    <button
                      key={f.id}
                      onClick={() => handleSelect(f)}
                      className="w-full flex items-center gap-2 px-2 py-2 hover:bg-[var(--brand-input-bg)] rounded-md text-left text-sm"
                    >
                      {foundry ? <SlotTile expandable={false} showState={false} label={f.brand || t('slot.filament')} slot={{ slot_number: slot.slot_number, color: f.display_name || f.name, material_type: f.material, color_hex: f.color_hex, remaining_weight: f.remaining_weight }} /> : <>                      <SpoolRing
                        color={f.color_hex ? `#${f.color_hex}` : '#666'}
                        size={20}
                      />
                      <span className="truncate flex-1">{f.name}</span>
                      {f.remaining_weight && (
                        <span className="text-xs text-[var(--brand-text-secondary)]">{Math.round(f.remaining_weight)}g</span>
                      )}
</>}
                    </button>
                  ))}
                </>
              )}
              {libraryFilaments.length > 0 && (
                <>
                  <div className="text-xs text-[var(--brand-text-secondary)] font-medium px-1 py-1 mt-2">{t('slot.library')}</div>
                  {libraryFilaments.slice(0, 20).map(f => (
                    <button
                      key={f.id}
                      onClick={() => handleSelect(f)}
                      className="w-full flex items-center gap-2 px-2 py-2 hover:bg-[var(--brand-input-bg)] rounded-md text-left text-sm"
                    >
                      {foundry ? <SlotTile expandable={false} showState={false} label={f.brand || t('slot.filament')} slot={{ slot_number: slot.slot_number, color: f.display_name || f.name, material_type: f.material, color_hex: f.color_hex, remaining_weight: f.remaining_weight }} /> : <>                      <SpoolRing
                        color={f.color_hex ? `#${f.color_hex}` : '#666'}
                        size={20}
                      />
                      <span className="truncate">{f.display_name}</span>
</>}
                    </button>
                  ))}
                </>
              )}
              {filteredFilaments.length === 0 && visibleSealed.length === 0 && (
                <PageState kind="empty" className="text-sm text-[var(--brand-text-muted)] px-1 py-4 text-center">{t('slot.no_filaments')}</PageState>
              )}
            </div>
            </>}
            <div data-modal-footer className="flex gap-2 mt-4 shrink-0 max-sm:pb-[env(safe-area-inset-bottom)]">
              <button disabled={choosing || slot.spool_change_pending} onClick={handleClear} className="flex-1 text-sm bg-[var(--brand-input-bg)] hover:brightness-110 rounded-md py-2 max-sm:min-h-11">{t('common.clear')}</button>
              <button onClick={dismiss} className="flex-1 text-sm bg-[var(--brand-input-bg)] hover:brightness-110 rounded-md py-2 max-sm:min-h-11">{t('common.cancel')}</button>
            </div>
            </>}
          </div>
        </div>, document.body
      )}
    </>
  )
}
