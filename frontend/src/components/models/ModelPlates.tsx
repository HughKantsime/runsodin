import { useTranslation } from '../../contexts/I18nContext'
import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { models } from '../../api'
import Button from '../ui/Button'
import { formatHours } from '../../utils/shared'

export default function ModelPlates({ model, onSchedule }) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const { data, isLoading, error } = useQuery({
    queryKey: ['model-plates', model.id],
    queryFn: () => models.plates(model.id),
    enabled: open,
    staleTime: 0,
  })
  return <details className="mt-3 text-xs" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary className="cursor-pointer">{t('library.plates')}</summary>
    {open && <div className="mt-2 space-y-2">
      {isLoading && <p>{t('library.loading_plates')}</p>}
      {error && <p role="alert">{t('library.unable_to_load_plates_close_and')}</p>}
      {data?.target_printer_id && <p>{t('library.bound_to_printer_number', { number: data.target_printer_id })}</p>}
      {data?.plates.map(plate => <div key={plate.plate_index} className="flex flex-wrap items-center gap-2">
        <span>{t('library.plate_number', { number: plate.plate_index + 1 })}</span>
        <span>{plate.print_time_seconds == null ? t('library.time_unknown') : formatHours(plate.print_time_seconds / 3600, t)} · {plate.filament_grams == null ? t('library.filament_unknown') : `${plate.filament_grams} g`}</span>
        {plate.is_sliced
          ? <Button size="sm" onClick={() => onSchedule({ ...model, selectedPlateIndex: plate.plate_index })}>{t('library.schedule_plate_number', { number: plate.plate_index + 1 })}</Button>
          : <span>{t('library.requires_slicing')}</span>}
      </div>)}
      {data && !data.plates.length && <p>{t('library.no_embedded_plates')}</p>}
    </div>}
  </details>
}
