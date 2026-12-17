import { useTranslation } from '../../contexts/I18nContext'
import type { PrinterTrayReading } from '../../types/inventory'
import { formatMinutesAgo } from '../../utils/relativeTime'
import { useNow } from '../foundry/data'

function ReadingAge({ at }: { at: string }) {
  const { t } = useTranslation()
  const age = formatMinutesAgo((useNow() - Date.parse(at)) / 60000, t)
  return <time dateTime={at}>{age}</time>
}

export default function PrinterGramReading({ reading, balance }: {
  reading?: PrinterTrayReading | null
  balance?: number | null
}) {
  const { t } = useTranslation()
  if (!reading) return null
  return <span className="block text-xs text-[var(--brand-text-muted)]">
    {t('slot.grams', { grams: reading.grams })} · <ReadingAge at={reading.observed_at} />
    {reading.disagrees && balance != null && <span className="block">{t('slot.disagrees', { balance: Math.round(balance), grams: reading.grams })}</span>}
  </span>
}
