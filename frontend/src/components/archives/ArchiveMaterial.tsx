import { useTranslation } from '../../contexts/I18nContext'
import { materialLabel } from '../../utils/shared'
import type { Archive } from '../../types/archive'

// `format` lets a page print the amount in its own number style; the default keeps one decimal.
export function ArchiveFilament({ archive, format }: { archive: Pick<Archive, 'filament_used_grams' | 'ams_grams' | 'ams_incomplete' | 'consumption'>; format?: (grams: number) => string }) {
  const { t } = useTranslation()
  const grams = archive.filament_used_grams
  if (grams == null) return '--'
  const show = format ?? ((value: number) => `${Number(value).toFixed(1)}g`)
  if (archive.ams_grams == null && !archive.ams_incomplete) return show(grams)
  return <span className="whitespace-normal">
    {show(grams)} <small>{archive.consumption?.some(line => line.grams_recorded != null) ? t('archive.corrected_total') : t('archive.from_the_sliced_file')}</small>
    <small className="block text-[var(--brand-text-muted)]">
      {archive.ams_grams == null ? t('archive.ams_reading_incomplete') : t('archive.ams_reading_value', { value: show(archive.ams_grams).replace(/g$/, '') })}
    </small>
  </span>
}

export default function ArchiveMaterial({ archive }: { archive: Pick<Archive, 'materials' | 'material_source'> }) {
  const { t } = useTranslation()
  const materials = archive.materials ?? []
  if (!materials.length) return <span title={t('archive.not_recorded_for_this_print')} aria-label={t('archive.material_not_recorded_for_this_print')}>—</span>
  return <span>{materials.slice(0, 3).map(m => materialLabel(m.material)).join(' + ')}
    {materials.length > 3 && ` +${materials.length - 3}`}
    {(archive.material_source === 'file' || archive.material_source === 'job') && <small>{archive.material_source === 'file' ? t('archive.from_file') : t('archive.from_job')}</small>}
  </span>
}
