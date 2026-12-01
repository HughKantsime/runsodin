import type { PrinterTrayReading } from '../../types/inventory'
import { formatMinutesAgo } from '../../utils/relativeTime'
import { useNow } from '../foundry/data'

function ReadingAge({ at }: { at: string }) {
  const age = formatMinutesAgo((useNow() - Date.parse(at)) / 60000)
  return <time dateTime={at}>{age}</time>
}

export default function PrinterGramReading({ reading, balance }: {
  reading?: PrinterTrayReading | null
  balance?: number | null
}) {
  if (!reading) return null
  return <span className="block text-xs text-[var(--brand-text-muted)]">
    Printer reports {reading.grams} g · <ReadingAge at={reading.observed_at} />
    {reading.disagrees && balance != null && <span className="block">Counts differ. ODIN shows {Math.round(balance)} g and the printer reports {reading.grams} g.</span>}
  </span>
}
