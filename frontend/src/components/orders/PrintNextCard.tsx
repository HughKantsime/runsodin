import { useTranslation } from '../../contexts/I18nContext'
import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { getEducationMode } from '../../api/system'
import { Link } from 'react-router-dom'
import { replenishment, PrintNextList } from '../../api/replenishment'
import { canDo } from '../../permissions'
import { useLicense } from '../../LicenseContext'

/** Dashboard card: shown only when a product needs printing. Uses recorded counts; never asks Square. */
export default function PrintNextCard() {
  const { t } = useTranslation()
  const { data: educationMode } = useQuery({
    queryKey: ['education-mode'], queryFn: getEducationMode, staleTime: 30000,
  })
  const license = useLicense()
  const allowed = educationMode?.enabled === false && license.hasFeature('products') && canDo('products.assortment_preview')
  const [list, setList] = useState<PrintNextList | null>(null)
  useEffect(() => {
    let live = true
    if (allowed) replenishment.list(true, true).then(next => { if (live) setList(next) }).catch(() => { if (live) setList(null) })
    return () => { live = false }
  }, [allowed])
  if (!allowed || !list || list.work_hidden || !list.print_next_count) return null
  const top = list.rows.filter(row => row.rank).slice(0, 3)
  return <section aria-labelledby="print-next-card-title" className="mb-6 rounded-md border border-amber-500/60 bg-[var(--brand-card-bg)] p-4 text-sm">
    <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
      <div className="min-w-0">
        <h2 id="print-next-card-title" className="font-display text-base font-bold">{t('nextPrint.below', { count: list.print_next_count })}</h2>
        {top.length > 0 && <ul className="mt-1 break-words">{top.map(row => <li key={row.product_id}>{t('nextPrint.suggested', { name: row.product_name, quantity: row.on_hand?.quantity ?? '?', count: row.plates_needed })}</li>)}</ul>}
      </div>
      <Link to="/products" className="inline-flex min-h-[44px] items-center justify-center rounded-md border border-[var(--brand-card-border)] px-3 py-2 text-[var(--brand-primary)]">{t('nextPrint.open_print_next')}</Link>
    </div>
  </section>
}
