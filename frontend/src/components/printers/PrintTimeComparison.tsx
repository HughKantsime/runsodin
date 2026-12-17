import { useTranslation } from '../../contexts/I18nContext'
import type { Printer } from '../../types/printer'

export default function PrintTimeComparison({ factor, samples, used_for_planning }: NonNullable<Printer['real_print_times']>) {
  const { t } = useTranslation()
  const difference = Math.abs(Math.round(factor * 1000) - 1000)
  const values = { count: samples, percent: Math.round(difference / 10) }
  const comparison = difference <= 20 ? t('compare.near', values)
    : factor >= 1.5 ? t('compare.min_longer', values)
    : factor <= 0.8 ? t('compare.min_shorter', values)
    : factor > 1 ? t('compare.longer', values) : t('compare.shorter', values)
  return (
    <p className="mb-4 text-sm text-[var(--brand-text-secondary)]">
      {comparison} {used_for_planning ? t('compare.used') : t('compare.original')}
    </p>
  )
}
