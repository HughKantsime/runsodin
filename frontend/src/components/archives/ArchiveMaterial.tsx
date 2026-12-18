import type { Archive } from '../../types/archive'

export function ArchiveFilament({ archive }: { archive: Pick<Archive, 'filament_used_grams' | 'ams_grams' | 'ams_incomplete'> }) {
  const grams = archive.filament_used_grams
  if (grams == null) return '--'
  if (archive.ams_grams == null && !archive.ams_incomplete) return `${grams.toFixed(1)}g`
  return <span className="whitespace-normal">
    {grams.toFixed(1)}g <small>From the sliced file</small>
    <small className="block text-[var(--brand-text-muted)]">
      {archive.ams_grams == null ? 'AMS reading (incomplete)' : `AMS reading ${archive.ams_grams.toFixed(1)}g`}
    </small>
  </span>
}

export default function ArchiveMaterial({ archive }: { archive: Pick<Archive, 'materials' | 'material_source'> }) {
  const materials = archive.materials ?? []
  if (!materials.length) return <span title="Not recorded for this print" aria-label="Material not recorded for this print">—</span>
  return <span>{materials.slice(0, 3).map(m => m.material).join(' + ')}
    {materials.length > 3 && ` +${materials.length - 3}`}
    {(archive.material_source === 'file' || archive.material_source === 'job') && <small> (from {archive.material_source})</small>}
  </span>
}
