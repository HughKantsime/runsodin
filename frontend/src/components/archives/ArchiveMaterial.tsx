import { useTranslation } from '../../contexts/I18nContext'
import { materialLabel } from '../../utils/shared'
import type { Archive } from '../../types/archive'

export default function ArchiveMaterial({ archive }: { archive: Pick<Archive, 'materials' | 'material_source'> }) {
  const { t } = useTranslation()
  const materials = archive.materials ?? []
  if (!materials.length) return <span title={t('archive.not_recorded_for_this_print')} aria-label={t('archive.material_not_recorded_for_this_print')}>—</span>
  return <span>{materials.slice(0, 3).map(m => materialLabel(m.material)).join(' + ')}
    {materials.length > 3 && ` +${materials.length - 3}`}
    {(archive.material_source === 'file' || archive.material_source === 'job') && <small>{archive.material_source === 'file' ? t('archive.from_file') : t('archive.from_job')}</small>}
  </span>
}
