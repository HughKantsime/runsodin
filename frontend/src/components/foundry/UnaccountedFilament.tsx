import { useTranslation } from '../../contexts/I18nContext'
import { causeText } from '../../i18n/accountingCause'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { archives } from '../../api'
import { canDo } from '../../permissions'

export default function UnaccountedFilament() {
  const { t } = useTranslation()
  const permitted = canDo('archives.settle_filament')
  const result = useQuery({ queryKey: ['archive-accounting-summary'], queryFn: archives.accountingSummary, enabled: permitted, retry: false })
  if (!permitted || result.isError || !result.data?.unresolved) return null
  return <p className="my-3 text-sm"><Link to="/archives/settle" className="underline">
    {t('floor.unsettled', { count: result.data.unresolved })}
  </Link>{result.data.by_cause[0] && <> · {causeText(t, result.data.by_cause[0]).title}</>}</p>
}
