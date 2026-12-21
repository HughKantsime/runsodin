import type { ReactNode } from 'react'
import { useTranslation } from '../../contexts/I18nContext'
import { materialLabel } from '../../utils/shared'

interface RunoutSlot {
  slot_number: number
  display_name?: string | null
  material_type?: string | null
  filament_type?: string
  do_not_feed?: boolean
  do_not_feed_note?: string | null
}

export function RunoutLabels({ slot }: { slot: RunoutSlot }) {
  const { t } = useTranslation()
  const material = materialLabel(slot.material_type || slot.filament_type)
  return <>
    <SlotLabel text={t('slot.runout')} />
    {material !== 'Empty' && <SlotLabel text={t('slot.last_loaded', { material })} />}
    <SlotLabel text={slot.display_name || t('slot.name', { number: slot.slot_number })} />
    {slot.do_not_feed && <span className="text-xs font-semibold" title={slot.do_not_feed_note || undefined}>{t('slot.blocked')}</span>}
  </>
}

export default function SlotLabel({ text, children, singleLine = false, numeric = false }: { text: string; children?: ReactNode; singleLine?: boolean; numeric?: boolean }) {
  return <span title={text} className={`${numeric ? 'printer-number ' : ''}slot-label w-full min-w-0 overflow-hidden text-xs text-[var(--brand-text-secondary)] ${singleLine ? 'truncate' : 'line-clamp-2 [overflow-wrap:anywhere]'}`}>{children ?? text}</span>
}
