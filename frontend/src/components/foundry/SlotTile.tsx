import { useTranslation } from '../../contexts/I18nContext'
import { english } from '../../i18n/translate'
import PrinterGramReading from '../inventory/PrinterGramReading'
import { useId, useState } from 'react'
import type { FilamentSlot } from '../../types'
import { materialLabel, unassignedTray } from '../../utils/shared'
import { number } from './data'

export type SlotState = 'loaded' | 'feeding' | 'empty' | 'runout' | 'blocked' | 'changed' | 'support'
export type SlotData = Omit<Partial<FilamentSlot>, 'filament_type'> & { slot_number: number; filament_type?: string; display_name?: string | null; catalogue_name?: string | null; catalogue_choices?: { id: number; name: string }[]; mapping_status?: string | null }
export function slotLabel(apiType: string | null | undefined, n: number, t = english) {
  if (apiType === 'bambu' && n >= 17 && n <= 24) return n === 17 ? 'HT' : `HT ${n - 16}`
  if (apiType === 'bambu' && n >= 1 && n <= 16) return `AMS ${Math.floor((n - 1) / 4) + 1} · ${(n - 1) % 4 + 1}`
  if (apiType === 'anycubic_lan') return n <= 4 ? `ACE · ${n}` : `ACE ${Math.floor((n - 1) / 4) + 1} · ${(n - 1) % 4 + 1}`
  return t('slot.name', { number: n })
}
export function slotState(slot: SlotData): SlotState {
  if (slot.device_status === 'runout') return 'runout'
  if (slot.do_not_feed) return 'blocked'
  if (slot.spool_change_pending) return 'changed'
  if (slot.filament_type === 'empty') return 'empty'
  if (['SUPPORT', 'PLA_SUPPORT', 'PVA', 'HIPS'].includes(slot.filament_type || '')) return 'support'
  return 'loaded'
}
/** Feeding/blocked are explicit observations, never inferred from material.
 * Inside a selection button, expandable=false keeps the complete name visible. */
export default function SlotTile({ slot, apiType, state: explicitState, label, showState = true, variant = 'full', expandable = true }: { slot: SlotData; apiType?: string | null; state?: SlotState; label?: string; showState?: boolean; variant?: 'full' | 'compact'; expandable?: boolean }) {
  const { t } = useTranslation()
  const labels: Record<SlotState, string> = { loaded: t('slot.loaded'), feeding: t('slot.feeding'), empty: t('slot.no_spool'), runout: t('slot.runout'), blocked: t('slot.blocked'), changed: t('slot.changed'), support: t('slot.support') }
  const [expanded, setExpanded] = useState(false)
  const readingId = useId()
  const nozzle = variant === 'full' ? (slot.nozzle === 'right' ? t('floor.right_nozzle') : slot.nozzle === 'left' ? t('floor.left_nozzle') : '') : ''
  const canExpand = expandable && variant === 'full'
  const Tile = canExpand ? 'button' : 'span'
  const missing = slot.reported_by_printer === false
  const observed = slotState(slot)
  const state = observed === 'runout' || observed === 'blocked' ? observed : explicitState || observed
  const unavailable = slot.mapping_status && slot.mapping_status !== 'mapped'
  const code = slot.material_type || slot.filament_type
  const named = slot.color && slot.color !== code && !/^preset:|^#?[a-f0-9]{6}$/i.test(slot.color) ? slot.color : null
  const displayMaterial = code ? materialLabel(code, variant === 'compact') : null
  if (state === 'runout') return <span className="f-slot flex flex-col gap-1 text-xs [overflow-wrap:anywhere]" data-slot-state={state} data-variant={variant}>
    <span className="f-slot-label f-slot-message">{labels.runout}</span>
    {displayMaterial && code !== 'empty' && <span className="f-slot-state">{t('slot.last_loaded', { material: displayMaterial })}</span>}
    <span className="f-mono">{label || slot.display_name || slotLabel(apiType, slot.slot_number, t)}</span>
    {slot.do_not_feed && <span className="f-slot-state" title={slot.do_not_feed_note || undefined}>{labels.blocked}</span>}
  </span>
  const labelText = unavailable ? (slot.mapping_status === 'unavailable' ? t('slot.unavailable') : t('slot.unmapped')) : state === 'empty' ? t('slot.empty') : variant === 'compact' ? (displayMaterial || t('common.unknown')) : slot.catalogue_name || named || displayMaterial || t('slot.material')
  const stateText = missing ? t('slot.missing') : slot.do_not_feed || explicitState || slot.filament_type || slot.material_type ? labels[state] : t('slot.state')
  const color = slot.color_hex?.replace(/^#/, '')
  const remaining = !unavailable && number(slot.remaining_weight) && slot.remaining_weight >= 0 ? `${Math.round(slot.remaining_weight)} g` : !unavailable && number(slot.remaining) && slot.remaining >= 0 && slot.remaining <= 100 ? `${Math.round(slot.remaining)}%` : !unavailable && state !== 'empty' && (slot as any).assigned_spool_id != null ? t('slot.unmeasured') : null
  return <Tile type={canExpand ? 'button' : undefined} className="f-slot" style={missing ? { height: 'auto' } : undefined} data-expanded={variant === 'full' && (!expandable || expanded)}
    aria-describedby={canExpand && slot.printer_reading && !unavailable ? readingId : undefined}
    aria-expanded={canExpand ? expanded : undefined}
    aria-label={canExpand ? `${expanded ? t('slot.fold', { name: labelText }) : t('slot.expand', { name: labelText })} · ${label || slot.display_name || slotLabel(apiType, slot.slot_number, t)}${nozzle ? ` · ${nozzle}` : ''}${missing || (!unavailable && showState) ? ` · ${stateText}` : ''}` : undefined}
    onClick={canExpand ? event => { event.stopPropagation(); setExpanded(!expanded) } : undefined} data-slot-state={state} data-variant={variant} title={variant === 'compact' ? `${labelText} · ${label || slotLabel(apiType, slot.slot_number, t)} · ${stateText}` : undefined}>
    <span className="f-swatch" aria-hidden="true" style={{ backgroundColor: !unavailable && state !== 'empty' && color && /^[a-f0-9]{6,8}$/i.test(color) ? `#${color}` : undefined }} />
    <span className={unavailable || state === 'empty' || !displayMaterial ? 'f-slot-label f-slot-message' : 'f-slot-label'} title={labelText}>{labelText}</span>
    {variant === 'full' && !unavailable && state !== 'empty' && slot.catalogue_name && displayMaterial && <span className="f-slot-state">{displayMaterial}</span>}
    {variant === 'full' && !!slot.catalogue_choices?.length && <span className="f-slot-state">{t('slot.choose')}</span>}
    {variant === 'full' && slot.preset && !unavailable && <span className="f-slot-preset" title={slot.preset}>{t('slot.preset', { name: slot.preset.replace(/^preset:\s*/i, '') })}</span>}
    <span className="f-mono">{label || (variant === 'compact' ? (apiType === 'bambu' && slot.slot_number >= 17 ? slotLabel(apiType, slot.slot_number, t) : slot.slot_number) : slot.display_name || slotLabel(apiType, slot.slot_number, t))}</span>
    {nozzle && <span className="text-xs">{nozzle}</span>}
    {(missing || (!unavailable && showState)) && <span title={slot.do_not_feed ? slot.do_not_feed_note || t('slot.blocked') : undefined} className={missing ? 'text-xs [overflow-wrap:anywhere]' : variant === 'compact' ? 'sr-only' : 'f-slot-state'}>{stateText}</span>}
    {missing && slot.do_not_feed && <span className="f-slot-state">{labels.blocked}</span>}
    {variant === 'full' && <span className="f-mono">{state !== 'empty' && unassignedTray(slot) && !slot.printer_reading && remaining == null
      ? t('slot.unassigned') : slot.printer_reading && !unavailable
      ? t('slot.balance', { amount: number(slot.remaining_weight) ? Math.round(slot.remaining_weight) + ' g' : t('slot.unknown') }) : t('slot.remaining', { amount: remaining ?? t('slot.unknown') })}</span>}
    {variant === 'full' && slot.printer_reading && !unavailable && <span id={readingId}><PrinterGramReading reading={slot.printer_reading} balance={slot.remaining_weight} /></span>}
  </Tile>
}
