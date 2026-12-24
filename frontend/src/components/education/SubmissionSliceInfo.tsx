import { useTranslation } from '../../contexts/I18nContext'
import { materialLabel } from '../../utils/shared'
import { useFoundry } from '../../hooks/themePreferences'
import SlotTile from '../foundry/SlotTile'
import { useQuery } from '@tanstack/react-query'
import { fetchAPI } from '../../api/client'

type Slice = {
  plates: Array<{ plate: string; estimated_seconds: string; filaments: Array<{ source_slot: string; material: string; color: string }> }>
  selected_plate_index: number
  slots: Array<{ slot_number: number; filament_type: string; color_hex: string | null; loaded_at: string | null }>
  freshness: string
}

export default function SubmissionSliceInfo({ id, revision, printerId, orgId, audience = '' }: { id: number; revision: number; printerId?: number; orgId?: number | null; audience?: string }) {
  const { t } = useTranslation()
  const foundry = useFoundry()
  const params = new URLSearchParams()
  if (printerId) params.set('printer_id', String(printerId))
  if (orgId) params.set('org_id', String(orgId))
  const query = useQuery({ queryKey: ['education-slice-info', audience, id, revision, printerId, orgId],
    queryFn: () => fetchAPI<Slice>(`/education/submissions/${id}/slice-info${params.toString() ? `?${params}` : ''}`) })
  if (query.isLoading) return <p>{t('edu.reading_verified_slice_metadata')}</p>
  if (!query.data) return <p role="status">{t('edu.slice_metadata_unavailable')} {query.error?.message}</p>
  const data = query.data
  const plate = data.plates.find(p => Number(p.plate) === data.selected_plate_index + 1)
  const mismatch = plate?.filaments.some(f => {
    const slot = data.slots.find(s => s.slot_number === Number(f.source_slot))
    return slot && slot.filament_type && slot.filament_type.toUpperCase() !== f.material?.toUpperCase()
  })
  return <section className="my-2 text-xs" aria-label={t('edu.slice_and_loaded_filament_information')}>
    {data.plates.map(p => <div key={p.plate}>
      <strong>{t('edu.plate', { number: p.plate })}</strong> · {p.estimated_seconds ? t('edu.estimate', { minutes: Math.round(Number(p.estimated_seconds) / 60) }) : t('edu.no_estimate')}
      {p.filaments.map(f => <p key={f.source_slot}>{t('edu.sliced', { material: f.material ? materialLabel(f.material) : t('edu.unknown_material'), color: f.color || t('edu.unknown_color'), slot: f.source_slot })}</p>)}
    </div>)}
    {printerId && <div><strong>{t('edu.loaded_printer_slots')}</strong><p>{data.freshness}</p>
      {data.slots.map(s => foundry ? <div key={s.slot_number}><SlotTile slot={s} /><p>{t('edu.seen', { time: s.loaded_at || t('edu.time_unknown') })}</p></div> : <p key={s.slot_number}>{t('edu.slot', { slot: s.slot_number, material: materialLabel(s.filament_type), color: s.color_hex || t('edu.unknown_color'), time: s.loaded_at || t('edu.time_unknown') })}</p>)}
      {!data.slots.length && <p>{t('edu.no_recorded_slots')}</p>}
    </div>}
    {mismatch && <p role="alert" className="text-[var(--status-warning)]">{t('edu.filament_mismatch_sliced_material_differs_from_the')}</p>}
  </section>
}
