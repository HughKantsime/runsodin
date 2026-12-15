import PrinterGramReading from '../inventory/PrinterGramReading'
import { useId, useState } from 'react'
import type { FilamentSlot } from '../../types'
import { materialLabel, nozzleLabel, SLOT_NOT_REPORTED } from '../../utils/shared'
import { number } from './data'

export type SlotState = 'loaded' | 'feeding' | 'empty' | 'blocked' | 'changed' | 'support'
export type SlotData = Omit<Partial<FilamentSlot>, 'filament_type'> & { slot_number: number; filament_type?: string; display_name?: string | null; catalogue_name?: string | null; catalogue_choices?: { id: number; name: string }[]; mapping_status?: string | null }
const labels: Record<SlotState, string> = { loaded: 'Loaded', feeding: 'Feeding now', empty: 'No spool', blocked: 'Do not feed', changed: 'Spool changed?', support: 'Support only' }
export function slotLabel(apiType: string | null | undefined, n: number) {
  if (apiType === 'bambu' && n >= 17 && n <= 24) return n === 17 ? 'HT' : `HT ${n - 16}`
  if (apiType === 'bambu' && n >= 1 && n <= 16) return `AMS ${Math.floor((n - 1) / 4) + 1} · ${(n - 1) % 4 + 1}`
  if (apiType === 'anycubic_lan') return n <= 4 ? `ACE · ${n}` : `ACE ${Math.floor((n - 1) / 4) + 1} · ${(n - 1) % 4 + 1}`
  return `Slot ${n}`
}
export function slotState(slot: SlotData): SlotState {
  if (slot.do_not_feed) return 'blocked'
  if (slot.spool_change_pending) return 'changed'
  if (slot.filament_type === 'empty') return 'empty'
  if (['SUPPORT', 'PLA_SUPPORT', 'PVA', 'HIPS'].includes(slot.filament_type || '')) return 'support'
  return 'loaded'
}
/** Feeding/blocked are explicit observations, never inferred from material.
 * Inside a selection button, expandable=false keeps the complete name visible. */
export default function SlotTile({ slot, apiType, state: explicitState, label, showState = true, variant = 'full', expandable = true }: { slot: SlotData; apiType?: string | null; state?: SlotState; label?: string; showState?: boolean; variant?: 'full' | 'compact'; expandable?: boolean }) {
  const [expanded, setExpanded] = useState(false)
  const readingId = useId()
  const nozzle = variant === 'full' ? nozzleLabel(slot.nozzle) : ''
  const canExpand = expandable && variant === 'full'
  const Tile = canExpand ? 'button' : 'span'
  const missing = slot.reported_by_printer === false
  const state = slot.do_not_feed ? 'blocked' : explicitState || slotState(slot)
  const unavailable = slot.mapping_status && slot.mapping_status !== 'mapped'
  const code = slot.material_type || slot.filament_type
  const named = slot.color && slot.color !== code && !/^preset:|^#?[a-f0-9]{6}$/i.test(slot.color) ? slot.color : null
  const displayMaterial = code ? materialLabel(code, variant === 'compact') : null
  const labelText = unavailable ? (slot.mapping_status === 'unavailable' ? 'Spool unavailable' : 'Unmapped') : state === 'empty' ? 'Empty' : variant === 'compact' ? (displayMaterial || 'Unknown') : slot.catalogue_name || named || displayMaterial || 'Material unknown'
  const stateText = missing ? SLOT_NOT_REPORTED : slot.do_not_feed || explicitState || slot.filament_type || slot.material_type ? labels[state] : 'State unknown'
  const color = slot.color_hex?.replace(/^#/, '')
  const remaining = !unavailable && number(slot.remaining_weight) && slot.remaining_weight >= 0 ? `${Math.round(slot.remaining_weight)} g` : !unavailable && number(slot.remaining) && slot.remaining >= 0 && slot.remaining <= 100 ? `${Math.round(slot.remaining)}%` : !unavailable && state !== 'empty' && (slot as any).assigned_spool_id != null ? 'not measured on this printer model' : 'unknown'
  return <Tile type={canExpand ? 'button' : undefined} className="f-slot" style={missing ? { height: 'auto' } : undefined} data-expanded={variant === 'full' && (!expandable || expanded)}
    aria-describedby={canExpand && slot.printer_reading && !unavailable ? readingId : undefined}
    aria-expanded={canExpand ? expanded : undefined}
    aria-label={canExpand ? `${expanded ? 'Collapse' : 'Show full'} filament name: ${labelText} · ${label || slot.display_name || slotLabel(apiType, slot.slot_number)}${nozzle ? ` · ${nozzle}` : ''}${missing || (!unavailable && showState) ? ` · ${stateText}` : ''}` : undefined}
    onClick={canExpand ? event => { event.stopPropagation(); setExpanded(!expanded) } : undefined} data-slot-state={state} data-variant={variant} title={variant === 'compact' ? `${labelText} · ${label || slotLabel(apiType, slot.slot_number)} · ${stateText}` : undefined}>
    <span className="f-swatch" aria-hidden="true" style={{ backgroundColor: !unavailable && state !== 'empty' && color && /^[a-f0-9]{6,8}$/i.test(color) ? `#${color}` : undefined }} />
    <span className="f-slot-label" title={labelText}>{labelText}</span>
    {variant === 'full' && !unavailable && state !== 'empty' && slot.catalogue_name && displayMaterial && <span className="f-slot-state">{displayMaterial}</span>}
    {variant === 'full' && !!slot.catalogue_choices?.length && <span className="f-slot-state">Choose catalogue name</span>}
    {variant === 'full' && slot.preset && !unavailable && <span className="f-slot-preset" title={slot.preset}>Preset: {slot.preset.replace(/^preset:\s*/i, '')}</span>}
    <span className="f-mono">{label || (variant === 'compact' ? (apiType === 'bambu' && slot.slot_number >= 17 ? slotLabel(apiType, slot.slot_number) : slot.slot_number) : slot.display_name || slotLabel(apiType, slot.slot_number))}</span>
    {nozzle && <span className="text-xs">{nozzle}</span>}
    {(missing || (!unavailable && showState)) && <span title={slot.do_not_feed ? slot.do_not_feed_note || 'Do not feed' : undefined} className={missing ? 'text-xs [overflow-wrap:anywhere]' : variant === 'compact' ? 'sr-only' : 'f-slot-state'}>{stateText}</span>}
    {missing && slot.do_not_feed && <span className="f-slot-state">{labels.blocked}</span>}
    {variant === 'full' && <span className="f-mono">{slot.printer_reading && !unavailable
      ? `ODIN balance ${number(slot.remaining_weight) ? Math.round(slot.remaining_weight) + ' g' : 'unknown'}` : `Remaining ${remaining}`}</span>}
    {variant === 'full' && slot.printer_reading && !unavailable && <span id={readingId}><PrinterGramReading reading={slot.printer_reading} balance={slot.remaining_weight} /></span>}
  </Tile>
}
