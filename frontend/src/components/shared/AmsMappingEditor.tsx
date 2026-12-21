import { useTranslation } from '../../contexts/I18nContext'
import { english } from '../../i18n/translate'
import { amsSlotGroup, AMS_HT_FIRST_SLOT, materialLabel, nozzleLabel } from '../../utils/shared'
import { useFoundry } from '../../hooks/themePreferences'
import SlotTile, { slotLabel as deviceSlotLabel } from '../foundry/SlotTile'
import { useState } from 'react'
import type { ArchiveAmsPreview, ArchiveAmsSlot, AmsMapping } from '../../types/archive'

export type { AmsMapping } from '../../types/archive'

function disabledSlot(slot: ArchiveAmsSlot) {
  return slot.do_not_feed || slot.device_status === 'runout' || slot.device_status === 'empty' || slot.device_status === 'unreported'
}

// The context key prevents a selection for one file/printer leaking into another.
export function useAmsMapping(preview: ArchiveAmsPreview | null | undefined, context: string, stored?: number[] | null) {
  const [choice, setChoice] = useState<{ context: string; mapping: AmsMapping; enabled: boolean } | null>(null)
  const saved = stored?.flatMap((target, source) => target < 0 ? [] : [{ source_slot: source + 1, target_slot: target + 1 }])
  const rack = preview?.rack_mapping
  const initial = saved ?? rack
    ?? preview?.suggested_mapping.map(({ source_slot, target_slot }) => ({ source_slot, target_slot })) ?? []
  const complete = (mapping: AmsMapping) => !!preview?.required.length
    && (!rack || mapping.length === preview.required.length)
    && preview.required.every(req => mapping.some(m => m.source_slot === req.slot && preview.available.some(s => s.slot === m.target_slot && !disabledSlot(s) && (!rack || req.eligible?.includes(s.slot)))))
    && new Set(mapping.map(m => m.target_slot)).size === mapping.length
  const needsConfirmation = !stored && !!preview?.confirm_suggestions && preview.suggested_mapping.some(s => s.confidence === 'material_only')
  const selection = choice?.context === context ? choice : { context, mapping: initial, enabled: complete(initial) && !needsConfirmation }
  const valid = complete(selection.mapping)
  return {
    mapping: selection.mapping, enabled: selection.enabled, valid,
    value: selection.enabled && valid ? selection.mapping : undefined,
    // Picking the slots is the confirmation a held-back suggestion was waiting for.
    onChange: (mapping: AmsMapping) => setChoice({ ...selection, mapping, enabled: selection.enabled || (!!preview?.confirm_suggestions && complete(mapping)) }),
    onEnabledChange: (enabled: boolean) => setChoice({ ...selection, enabled }),
  }
}

// An S1 slot's colour name is only its material, so its hex is what tells same-material slots apart.
function slotLabel(slot: ArchiveAmsSlot, t = english) {
  if (slot.device_status === 'runout') return t('slot.runout')
  if (slot.device_status === 'unreported') return t('slot.missing')
  if (slot.device_status === 'empty' || (slot.filament_type || slot.material) === 'empty') return t('slot.empty')
  const name = slot.catalogue_name || (slot.color && slot.color !== slot.material ? slot.color : null)
  const hex = !name && slot.color_hex ? `#${slot.color_hex.replace(/^#/, '')}` : null
  return [name, slot.material ? materialLabel(slot.material) : null, hex].filter(Boolean).join(' ')
}

function rackHex(color?: string) {
  if (!color || !/^#?(?:[\da-f]{6}|[\da-f]{8})$/i.test(color)) return undefined
  return '#' + color.replace(/^#/, '')
}

function RackSwatch({ hex }: { hex?: string }) {
  return hex ? <span aria-hidden="true" className="ml-2 inline-block h-3 w-3 rounded-full border border-[var(--brand-card-border)]"
    style={{ backgroundColor: hex }} /> : null
}

export function RackSlotPreview({ preview, mapping = preview?.rack_mapping, onChange }: {
  preview?: ArchiveAmsPreview | null; mapping?: AmsMapping; onChange?: (value: AmsMapping) => void
}) {
  const { t } = useTranslation()
  if (!preview?.rack_mapping) return null
  return <section aria-label={t('mapping.rack_slot_preview')} className="space-y-2 my-3 text-sm">
    {preview.file_note && (!mapping?.length || !preview.required.some(file => file.tool)) && <p role="status">{preview.file_note}</p>}
    <ul className="space-y-2">{preview.required.map(file => {
      const position = mapping?.find(row => row.source_slot === file.slot)?.target_slot
      const tray = preview.available.find(row => row.slot === position)
      const fileHex = rackHex(file.color)
      const trayHex = rackHex(tray?.color_hex || tray?.color)
      return <li key={file.slot} className="min-w-0 break-words">
        <div>{t('mapping.filament', { slot: file.slot, other: file.material ? materialLabel(file.material) : t('slot.material'), detail: fileHex || file.color || t('mapping.colour_unknown') })}<RackSwatch hex={fileHex} /></div>
        {file.diameter && <div>{t('mapping.sliced_for_a_mm_tool', { diameter: file.diameter, tool: file.tool })}</div>}
        {position && <div>{t('mapping.position', { position, other: tray ? materialLabel(tray.material) : t('mapping.contents_unknown'), detail: trayHex || tray?.color || t('mapping.colour_unknown'), extra: tray?.externally_fed ? t('mapping.externally_fed') : '' })}<RackSwatch hex={trayHex} /></div>}
        {file.selection_note && preview.rack_mapping?.some(row => row.source_slot === file.slot && row.target_slot === position)
          && <p>{file.selection_note}</p>}
        {position && file.different_colors?.includes(position) && <strong>{t('mapping.colour_differs')}</strong>}
        {position && file.eligible && !file.eligible.includes(position) && <p>{t('mapping.position_is_unavailable_for_this', { position })}</p>}
        {onChange && file.eligible && <select aria-label={t('mapping.filament_position', { slot: file.slot })} value={position ?? ''}
          className="mt-1 w-full max-w-xs rounded border border-[var(--brand-card-border)] bg-[var(--brand-input-bg)] p-2"
          onChange={e => {
            const other = (mapping ?? []).filter(row => row.source_slot !== file.slot)
            if (e.target.value) other.push({source_slot: file.slot, target_slot: Number(e.target.value)})
            onChange(other.sort((a, b) => a.source_slot - b.source_slot))
          }}>
          <option value="">{t('mapping.choose_a_position')}</option>
          {position && !file.eligible.includes(position) && <option disabled value={position}>{t('mapping.position_unavailable', { position })}</option>}
          {preview.available.filter(s => file.eligible?.includes(s.slot)).map(s =>
            <option key={s.slot} value={s.slot}>{t('mapping.position', { position: s.slot, other: materialLabel(s.material), detail: rackHex(s.color_hex || s.color) || s.color || t('mapping.colour_unknown'), extra: s.externally_fed ? t('mapping.externally_fed') : '' })}</option>)}
        </select>}
      </li>
    })}</ul>
  </section>
}

export default function AmsMappingEditor({ preview, loading, error, mapping, enabled, valid, onChange, onEnabledChange, planned = false }: {
  planned?: boolean; preview?: ArchiveAmsPreview | null; loading?: boolean; error?: boolean;
  mapping: AmsMapping; enabled: boolean; valid: boolean;
  onChange: (value: AmsMapping) => void; onEnabledChange: (value: boolean) => void;
}) {
  const { t } = useTranslation()
  const foundry = useFoundry()
  if (preview?.rack_mapping && !loading && !error) return <>
    <RackSlotPreview preview={preview} mapping={mapping} onChange={onChange} />
    {!valid && mapping.length > 0 && <p role="status">{t('mapping.choose_a_separate_eligible_position')}</p>}
    {valid && <label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={enabled} onChange={e => onEnabledChange(e.target.checked)} />{t('mapping.use_this_mapping')}</label>}
  </>
  const htLabel = (n: number) => !preview?.confirm_suggestions && n >= AMS_HT_FIRST_SLOT ? amsSlotGroup(n)?.label : undefined
  return <section aria-label={t('mapping.ams_filament_mapping')} className="space-y-2 my-3">
    <h3 className="text-sm font-medium">{t('mapping.ams_filament_mapping')}</h3>
    {loading ? <p role="status">{t('mapping.loading_filament_mapping')}</p>
      : error ? <p role="alert">{t('mapping.filament_mapping_preview_unavailable')}</p>
      : !preview?.required.length ? <p className="text-xs">{preview?.file_note || t('mapping.the_original_file_lists_no')}</p>
      : <>
        <ul className="space-y-2">{preview.required.map(req => {
          const match = mapping.find(m => m.source_slot === req.slot)
          const target = preview.available.find(slot => slot.slot === match?.target_slot)
          const extruder = target?.nozzle === 'right' ? 0 : target?.nozzle === 'left' ? 1 : undefined
          return <li key={req.slot} className="flex min-w-0 flex-wrap items-center gap-2 text-xs">
            <span className="inline-block w-3 h-3 rounded-full border border-[var(--brand-card-border)]" style={{ background: req.color || 'transparent' }} />
            <label htmlFor={`ams-source-${req.slot}`}>{t('mapping.source', { slot: req.slot, other: req.material ? materialLabel(req.material) : t('common.unknown'), color: req.color })}</label>
            <span aria-hidden="true">→</span>
            {foundry ? <div className="f-slots w-full min-w-0" role="group" aria-label={t('mapping.filament_ams_slot', { slot: req.slot })}>
              <button type="button" aria-pressed={!match} onClick={() => onChange(mapping.filter(m => m.source_slot !== req.slot))}>{t('mapping.no_matching_slot')}</button>
              {preview.available.map(slot => <button type="button" className="f-slot-button" key={slot.slot} disabled={disabledSlot(slot)} aria-label={`${htLabel(slot.slot) || deviceSlotLabel(preview.confirm_suggestions ? "anycubic_lan" : "bambu", slot.slot, t)} (${slotLabel(slot, t)})${slot.nozzle ? ` · ${nozzleLabel(slot.nozzle, t)}` : ''}${slot.do_not_feed ? t('mapping.do_not_feed') : ""}`} aria-pressed={match?.target_slot === slot.slot}
                onClick={() => onChange([...mapping.filter(m => m.source_slot !== req.slot), { source_slot: req.slot, target_slot: slot.slot }].sort((a, b) => a.source_slot - b.source_slot))}>
                <SlotTile label={htLabel(slot.slot)} expandable={false} apiType={preview.confirm_suggestions ? "anycubic_lan" : "bambu"} slot={{ slot_number: slot.slot, device_status: slot.device_status, nozzle: slot.nozzle, filament_type: slot.filament_type || slot.material, material_type: slot.material, color: slotLabel(slot, t), color_hex: slot.color_hex, do_not_feed: slot.do_not_feed }} />
              </button>)}
            </div> : (            <select id={`ams-source-${req.slot}`} aria-label={t('mapping.filament_ams_slot', { slot: req.slot })}
              className="max-w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded p-1"
              value={match?.target_slot ?? ''} onChange={e => onChange([
                ...mapping.filter(m => m.source_slot !== req.slot),
                ...(e.target.value ? [{ source_slot: req.slot, target_slot: Number(e.target.value) }] : []),
              ].sort((a, b) => a.source_slot - b.source_slot))}>
              <option value="">{t('mapping.no_matching_slot')}</option>
              {preview.available.map(slot => <option key={slot.slot} value={slot.slot} disabled={disabledSlot(slot)}>{htLabel(slot.slot) || t('mapping.slot', { slot: slot.slot })}{slot.nozzle && ` · ${nozzleLabel(slot.nozzle, t)}`} ({slotLabel(slot, t)}){slot.do_not_feed ? t('mapping.do_not_feed') : ''}</option>)}
            </select>)}
            {target && extruder != null && req.extruder != null && extruder !== req.extruder &&
              <p role="status" className="w-full text-amber-500">{req.extruder === 0 || req.extruder === 1
                ? t('mapping.nozzle', { slot: target.slot, other: target.nozzle === 'right' ? t('rack.right') : t('rack.left'), detail: req.slot, extra: req.extruder === 0 ? t('rack.right') : t('rack.left') })
                : t('mapping.extruder', { slot: target.slot, extruder, detail: req.slot, extra: req.extruder })}</p>}
          </li>
        })}</ul>
        <label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={enabled} onChange={e => onEnabledChange(e.target.checked)} />{t('mapping.use_this_mapping')}</label>
        {enabled && !valid && <p role="alert">{t('mapping.choose_a_distinct_slot_for')}</p>}
        <p className="text-xs text-[var(--brand-text-muted)]">{planned ? t('mapping.plan_the_trays_now_load') : t('mapping.confirm_the_loaded_materials_before')}</p>
      </>}
  </section>
}
