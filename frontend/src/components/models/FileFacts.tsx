import { useTranslation } from '../../contexts/I18nContext'
import { english, type Translate } from '../../i18n/translate'
import { useState } from 'react'
import { ChevronDown } from 'lucide-react'
import clsx from 'clsx'
import type { FileFacts, PrinterFit } from '../../api/models'
import { getColorName } from '../../utils/colorNames'

// "Runs on N of your printers", counted by the server with the scheduler's own checks.
// The names open on click; with no fit it says which printer the file was sliced for.
export function PrinterFitLine({ fit, className = '' }: { fit?: PrinterFit | null; className?: string }) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  if (!fit || typeof fit.count !== 'number') return null
  const nozzleReasons = fit.nozzle_mismatches?.map(({ id, name, required, installed }) => (
    <span key={id} className="block break-words">{t('fit.nozzle_mismatch', { name, required, installed })}</span>
  ))
  if (fit.count === 0) {
    return (
      <p className={clsx('text-xs text-[var(--brand-muted)] break-words', className)}>
        {fit.sliced_for ? t('fit.sliced', { model: fit.sliced_for }) : t('fit.none')}
        {nozzleReasons}
      </p>
    )
  }
  return (
    <div className={clsx('text-xs min-w-0', className)}>
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen(value => !value)}
        className="inline-flex max-w-full items-center gap-1 text-left text-[var(--brand-text-secondary)] hover:underline"
      >
        <span>{t('fit.count', { count: fit.count })}</span>
        <ChevronDown size={12} aria-hidden="true" className={clsx('shrink-0 transition-transform', open && 'rotate-180')} />
      </button>
      {open && (
        <ul aria-label={t('fit.printers')} className="mt-1 flex flex-wrap gap-1">
          {fit.printers.map(printer => (
            <li key={printer.id} className="px-2 py-0.5 rounded-md bg-[var(--brand-input-bg)] text-[var(--brand-text-secondary)] break-all">{printer.name}</li>
          ))}
        </ul>
      )}
      {open && nozzleReasons}
    </div>
  )
}

const plateLabel = (value: string, t: Translate) => {
  switch (value) {
    case 'textured_plate': return t('library.textured_plate')
    case 'smooth_plate': return t('library.smooth_plate')
    case 'cool_plate': return t('library.cool_plate')
    case 'hot_plate': return t('library.hot_plate')
    case 'Textured PEI Plate': return t('library.textured_pei_plate')
    case 'Engineering Plate': return t('library.engineering_plate')
    case 'High Temp Plate': return t.locale === 'en' ? value : t('library.hot_plate')
    case 'Cool Plate': return t.locale === 'en' ? value : t('library.cool_plate')
    case 'Textured Cool Plate': return t('library.textured_cool_plate')
    case 'Cool Plate (SuperTack)': return t('library.cool_plate_supertack')
    case 'SuperTack Plate': return t('library.supertack_plate')
    default: return value
  }
}

function colorLabel(name: string, t: Translate) {
  switch (name) {
    case 'Black': return t('color.black')
    case 'White': return t('color.white')
    case 'Jade White': return t('color.jade_white')
    case 'Red': return t('color.red')
    case 'Green': return t('color.green')
    case 'Blue': return t('color.blue')
    case 'Yellow': return t('color.yellow')
    case 'Orange': return t('color.orange')
    case 'Purple': return t('color.purple')
    case 'Pink': return t('color.pink')
    case 'Brown': return t('color.brown')
    case 'Gray': return t('color.gray')
    case 'Silver': return t('color.silver')
    case 'Gold': return t('color.gold')
    case 'Cyan': return t('color.cyan')
    case 'Magenta': return t('color.magenta')
    case 'Navy': return t('color.navy')
    case 'Dark Green': return t('color.dark_green')
    case 'Saddle Brown': return t('color.saddle_brown')
    case 'Chocolate': return t('color.chocolate')
    case 'Khaki': return t('color.khaki')
    case 'Pale Green': return t('color.pale_green')
    case 'Light Blue': return t('color.light_blue')
    case 'Plum': return t('color.plum')
    case 'Wheat': return t('color.wheat')
    case 'Light Gray': return t('color.light_gray')
    case 'Dark Gray': return t('color.dark_gray')
    case 'Galaxy Purple': return t('color.galaxy_purple')
    default: return name
  }
}

// What the file says about how it was sliced. A fact the file does not state is not listed.
export function fileFactLabels(facts?: FileFacts | null, t: Translate = english): string[] {
  if (!facts) return []
  const labels: string[] = []
  if (typeof facts.nozzle_diameter === 'number' && facts.nozzle_diameter > 0) labels.push(t('fit.nozzle', { size: facts.nozzle_diameter }))
  if (typeof facts.layer_height === 'number' && facts.layer_height > 0) labels.push(t('fit.layers', { size: facts.layer_height }))
  const plate = typeof facts.plate_type === 'string' ? facts.plate_type.trim() : ''
  if (plate) labels.push(plateLabel(plate, t))
  if (typeof facts.supports === 'boolean') labels.push(facts.supports ? t('fit.on') : t('fit.off'))
  const colors = new Set<string>()
  for (const hex of Array.isArray(facts.filament_colors) ? facts.filament_colors : []) {
    const name = /^#?[0-9a-fA-F]{6}$/.test(String(hex)) ? getColorName(String(hex)) : null
    if (name) colors.add(colorLabel(name, t))
  }
  return [...labels, ...colors]
}

export function FileFactChips({ facts, className = '' }: { facts?: FileFacts | null; className?: string }) {
  const { t } = useTranslation()
  const labels = fileFactLabels(facts, t)
  if (!labels.length) return null
  return (
    <ul aria-label={t('fit.details')} className={clsx('flex flex-wrap gap-1', className)}>
      {labels.map(label => (
        <li key={label} className="px-2 py-0.5 bg-[var(--brand-card-border)]/60 text-[var(--brand-text-secondary)] rounded-md text-xs">{label}</li>
      ))}
    </ul>
  )
}
