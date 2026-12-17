import { useTranslation } from '../../contexts/I18nContext'
import { english, type Translate } from '../../i18n/translate'
import { useEffect, useState } from 'react'

export interface TrainingCrop { x: number; y: number; w: number; h: number }
type Key = keyof TrainingCrop
type Fields = Record<Key, string>

const cropFields = (t: Translate): [Key, string][] => [['x', t('labels.left')], ['y', t('labels.top')], ['w', t('labels.box_width')], ['h', t('labels.box_height')]]
const MIN_SIZE = 0.05
const FULL: Fields = { x: '0', y: '0', w: '1', h: '1' }

const toFields = (crop?: TrainingCrop | null): Fields =>
  crop ? { x: String(crop.x), y: String(crop.y), w: String(crop.w), h: String(crop.h) } : FULL

/** Same rules as the server: fractions of the frame, inside 0..1, at least 5% wide and tall. */
export function parseCrop(fields: Fields, t = english): { crop?: TrainingCrop; error?: string } {
  const values = {} as TrainingCrop
  for (const [key, label] of cropFields(t)) {
    const raw = fields[key].trim()
    const n = Number(raw)
    if (raw === '' || !Number.isFinite(n)) return { error: t('vis.number', { label }) }
    values[key] = Math.round(n * 10000) / 10000
  }
  if (values.x < 0 || values.x >= 1 || values.y < 0 || values.y >= 1) {
    return { error: t('vis.left_and_top_must_be_at_least') }
  }
  if (values.w < MIN_SIZE || values.h < MIN_SIZE || values.w > 1 || values.h > 1) {
    return { error: t('vis.size', { min: t.locale === 'en' ? MIN_SIZE : MIN_SIZE.toLocaleString(t.locale) }) }
  }
  if (values.x + values.w > 1 + 1e-9 || values.y + values.h > 1 + 1e-9) {
    return { error: t('vis.the_crop_must_stay_inside_the_frame') }
  }
  return { crop: values }
}

interface Props {
  name: string
  crop?: TrainingCrop | null
  onSave: (crop: TrainingCrop | null) => Promise<void>
}

export default function VisionTrainingCrop({ name, crop, onSave }: Props) {
  const { t } = useTranslation()
  const [fields, setFields] = useState<Fields>(toFields(crop))
  const [status, setStatus] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => { setFields(toFields(crop)) }, [crop?.x, crop?.y, crop?.w, crop?.h])

  const run = async (value: TrainingCrop | null) => {
    setBusy(true)
    try {
      await onSave(value)
      setFields(toFields(value))
      setStatus(value ? t('vis.crop_saved') : t('vis.full_frame'))
    } catch {
      setStatus(t('library.save_failed'))
    }
    setBusy(false)
  }

  const save = () => {
    const parsed = parseCrop(fields, t)
    if (parsed.error) { setStatus(parsed.error); return }
    void run(parsed.crop as TrainingCrop)
  }

  return (
    <div className="space-y-1.5 text-xs">
      <div className="text-[var(--brand-text-muted)]">
        {t('vis.training_bed_crop_fractions_of_the_frame')}
        {' '}{crop ? t('vis.cropped') : t('vis.full_frame_label')}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {cropFields(t).map(([key, label]) => (
          <label key={key} className="flex items-center gap-1">
            <span className="text-[var(--brand-text-muted)]">{label}</span>
            <input
              aria-label={t('vis.crop', { label, name })}
              type="number" min="0" max="1" step="0.01"
              value={fields[key]}
              onChange={e => setFields(f => ({ ...f, [key]: e.target.value }))}
              className="w-16 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-1 py-0.5"
            />
          </label>
        ))}
        <button type="button" onClick={save} disabled={busy}
          className="px-2 py-1 bg-[var(--brand-primary)] rounded-md disabled:opacity-50">{t('vis.save_crop')}</button>
        <button type="button" onClick={() => void run(null)} disabled={busy}
          className="px-2 py-1 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md disabled:opacity-50">{t('vis.full_frame')}</button>
        {status && <span role="status" className="text-[var(--brand-text-secondary)]">{status}</span>}
      </div>
    </div>
  )
}
