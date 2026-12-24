import { useEffect, useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { printers } from '../../api'
import type { ApiError } from '../../api/client'
import { platePlans, type Footprint, type PlatePlan } from '../../api/platePlans'
import { Button, SearchInput } from '../../components/ui'
import { useTranslation } from '../../contexts/I18nContext'
import { useOrg } from '../../contexts/OrgContext'
import { requestMessage } from '../../i18n/requestError'
import { canAccessPage, canDo } from '../../permissions'
import type { PrintFile } from '../../types'
import { displayName } from '../../utils/displayName'

const field = 'block mt-1 min-h-11 w-full min-w-0 rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-input-bg)] px-3 py-2'
export const panel = 'min-w-0 rounded-xl border border-[var(--brand-card-border)] bg-[var(--brand-card-bg)] p-4'

export function Refusal({ error, retry, reload }: { error: ApiError; retry?: () => void; reload?: () => void }) {
  const { t } = useTranslation()
  const conflict = error.status === 409 && reload
  return <div role="alert" className="my-2 space-y-2">
    <p>{error.status === 429 ? t('plans.busy') : requestMessage(error, t)}</p>
    {conflict ? <Button type="button" variant="secondary" onClick={reload}>{t('plans.reload')}</Button>
      : retry && <Button type="button" variant="secondary" onClick={retry}>{t('common.retry')}</Button>}
  </div>
}

export function LibraryPicker({ onPick, disabled }: { onPick: (file: PrintFile) => void; disabled?: boolean }) {
  const { t } = useTranslation()
  const { orgId } = useOrg()
  const [search, setSearch] = useState('')
  const [query, setQuery] = useState('')
  useEffect(() => {
    const timer = setTimeout(() => setQuery(search.trim()), 250)
    return () => clearTimeout(timer)
  }, [search])
  const files = useQuery({
    queryKey: ['print-files', 'planner', orgId, query],
    queryFn: () => platePlans.files(query, orgId), gcTime: 0, refetchInterval: false,
  })
  return <div className="grid gap-2 sm:grid-cols-2">
    <SearchInput value={search} onChange={e => setSearch(e.target.value)} maxLength={100} placeholder={t('plans.search')} className="min-w-0"
      onKeyDown={e => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) e.preventDefault() }} />
    <select aria-label={t('folder.file')} value="" className={field} disabled={disabled || query !== search.trim() || !files.data?.length}
      onChange={e => onPick(files.data.find(f => f.id === Number(e.target.value)))}>
      <option value="" disabled>{files.isLoading ? t('common.loading') : files.data?.length ? t('folder.file') : t('plans.noFiles')}</option>
      {files.data?.map(f => <option key={f.id} value={f.id}>{displayName(f, t('common.unnamed_print'))} · #{f.id}</option>)}
    </select>
    {files.error && <Refusal error={files.error} retry={files.refetch} />}
  </div>
}

type Row = Footprint & { print_file_id: number; copies: string }
type FormProps = { plan?: PlatePlan; saved: (plan: PlatePlan) => void; cancel: () => void; reload?: () => void }

export default function PlatePlanForm({ plan, saved, cancel, reload }: FormProps) {
  const { t, formatLocale } = useTranslation()
  const { orgId } = useOrg()
  const fleet = useQuery({ queryKey: ['printers', orgId], queryFn: () => printers.list(false, '', orgId), staleTime: 0 })
  const [name, setName] = useState(plan?.name ?? '')
  const [printerId, setPrinterId] = useState(plan?.printer_id ?? '')
  const [spacing, setSpacing] = useState(String(plan?.spacing_mm ?? 5))
  const [margin, setMargin] = useState(String(plan?.margin_mm ?? 5))
  const [rows, setRows] = useState<Row[]>(() => plan?.items.filter(i => i.available).map(i => ({ ...i, copies: String(i.count) })) ?? [])
  const target = fleet.data?.find(p => p.id === Number(printerId))
  const otherOrg = orgId != null && plan?.printer_id != null && fleet.isSuccess && !fleet.data.some(p => p.id === plan.printer_id)
  const needsBed = target && ![target.bed_x_mm, target.bed_y_mm].every(mm => Number.isFinite(mm) && mm > 0)
  const sizes = new Intl.NumberFormat(formatLocale, { maximumFractionDigits: 1 })
  const load = useMutation({
    mutationFn: (file: PrintFile) => platePlans.footprints(file.id),
    onSuccess: ({ footprints }, file) => {
      if (!footprints.length) return
      setRows(previous => {
        const others = previous.filter(row => row.print_file_id !== file.id)
        const copies = new Map(previous.filter(row => row.print_file_id === file.id).map(row => [row.object, row.copies]))
        return [...others, ...footprints.map(box => ({ ...box, print_file_id: file.id, copies: copies.get(box.object) ?? '' }))]
      })
    },
  })
  const items = rows.filter(row => row.copies !== '').map(row => ({
    print_file_id: row.print_file_id, object: row.object, count: Number(row.copies),
  }))
  const save = useMutation({
    mutationFn: () => platePlans.save({ name: name.trim(), printer_id: Number(printerId), spacing_mm: Number(spacing), margin_mm: Number(margin), items }, plan),
    onSuccess: saved,
  })
  const valid = !!name.trim() && !!target && !otherOrg && !needsBed && items.length > 0 &&
    [spacing, margin].every(value => value !== '' && Number.isFinite(Number(value)) && Number(value) >= 0) &&
    items.every(i => Number.isSafeInteger(i.count) && i.count > 0)
  return <form className={panel + ' max-w-3xl'} onSubmit={e => {
    e.preventDefault()
    if (valid && !save.isPending && !load.isPending) save.mutate()
  }}>
    <fieldset disabled={save.isPending} className="min-w-0 space-y-4">
      <legend className="text-lg font-semibold">{plan ? t('plans.edit') : t('plans.new')}</legend>
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="min-w-0">{t('common.name')}<input required maxLength={200} className={field} value={name} onChange={e => setName(e.target.value)} /></label>
        <label className="min-w-0">{t('common.printer')}
          <select required disabled={otherOrg} className={field} value={printerId} onChange={e => setPrinterId(e.target.value ? Number(e.target.value) : '')}>
            <option value="">{t('jobRun.choose_a_printer')}</option>
            {fleet.data?.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
          </select>
        </label>
        <label>{t('plans.spacing')}<input type="number" required min="0" step="any" className={field} value={spacing} onChange={e => setSpacing(e.target.value)} /></label>
        <label>{t('plans.margin')}<input type="number" required min="0" step="any" className={field} value={margin} onChange={e => setMargin(e.target.value)} /></label>
      </div>
      {fleet.error && <Refusal error={fleet.error} retry={fleet.refetch} />}
      {otherOrg && <p role="alert">{t('plans.otherOrg')}</p>}
      {needsBed && <p role="alert">{t('plans.bed')}{' '}
        {canAccessPage('printers') && canDo('printers.edit') && <Link className="underline" target="_blank" rel="noopener" to={`/printers?edit=${target.id}`}>{t('setupPrinter.edit_printer')}</Link>}
        <Button type="button" variant="ghost" onClick={() => fleet.refetch()}>{t('common.refresh')}</Button>
      </p>}
      <p>{t('plans.choose')}</p>
      <LibraryPicker disabled={load.isPending} onPick={file => load.mutate(file)} />
      {load.isPending && <p role="status">{t('common.loading')}</p>}
      {load.error && <Refusal error={load.error} retry={() => load.mutate(load.variables)} />}
      {load.data?.reason && <p role="status">{load.data.reason}</p>}
      {rows.map((row, index) => <div key={row.print_file_id + ':' + row.object} className="flex items-center justify-between gap-3 border-t border-[var(--brand-card-border)] pt-3">
        <div className="min-w-0">
          <div className="font-medium">{row.name} · #{row.print_file_id}</div>
          <div className="text-[var(--brand-text-secondary)]">{t('plans.size', { size: [row.w, row.d, row.h].map(sizes.format).join(' × ') })}</div>
        </div>
        <label className="w-24 shrink-0">{t('plans.copies')}
          <input className={field} aria-label={t('plans.copiesFor', { name: row.name })} type="number" min="1" step="1" inputMode="numeric" value={row.copies}
            onChange={e => setRows(rows.map((r, i) => i === index ? { ...r, copies: e.target.value } : r))} />
        </label>
      </div>)}
      {plan?.layout.some(p => p.sliced_print_file_id) && <p>{t('plans.reset')}</p>}
      {save.error && <Refusal error={save.error} reload={plan && reload} retry={(save.error as ApiError).status === 429 && valid ? () => save.mutate() : undefined} />}
      <div className="flex flex-wrap gap-2">
        <Button type="submit" disabled={!valid || load.isPending} loading={save.isPending}>{t('common.save')}</Button>
        <Button type="button" variant="secondary" onClick={cancel}>{t('common.cancel')}</Button>
      </div>
    </fieldset>
  </form>
}
