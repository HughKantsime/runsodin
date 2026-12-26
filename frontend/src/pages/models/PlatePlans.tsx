import { useState } from 'react'
import { useIsMutating, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, Navigate, useNavigate, useParams } from 'react-router-dom'
import { Download, Layers, Plus } from 'lucide-react'
import { printers, printFiles } from '../../api'
import { platePlans, projectName, type Plate, type PlatePlan } from '../../api/platePlans'
import { Button, EmptyState } from '../../components/ui'
import ConfirmModal from '../../components/shared/ConfirmModal'
import { useTranslation } from '../../contexts/I18nContext'
import { useOrg } from '../../contexts/OrgContext'
import { canDo } from '../../permissions'
import { formatDate } from '../../utils/shared'
import { displayName } from '../../utils/displayName'
import PlatePlanForm, { LibraryPicker, panel, Refusal } from './PlatePlanForm'

function PlanList({ create }: { create: () => void }) {
  const { t, formatLocale } = useTranslation()
  const { orgId } = useOrg()
  const [deleting, setDeleting] = useState<PlatePlan>()
  const client = useQueryClient()
  const list = useQuery({ queryKey: ['plate-plans'], queryFn: platePlans.list, staleTime: 0 })
  const fleet = useQuery({ queryKey: ['printers', orgId], queryFn: () => printers.list(false, '', orgId), enabled: !!list.data?.length })
  const remove = useMutation({
    mutationFn: platePlans.remove,
    onSuccess: (_, id) => {
      setDeleting(undefined)
      client.removeQueries({ queryKey: ['plate-plan', id] })
      client.invalidateQueries({ queryKey: ['plate-plans'] })
    },
  })
  if (list.error) return <Refusal error={list.error} retry={list.refetch} />
  if (!list.data) return <p role="status">{t('common.loading')}</p>
  const add = <Button icon={Plus} onClick={create}>{t('plans.new')}</Button>
  if (!list.data.length) return <EmptyState icon={Layers} title={t('plans.empty')} description={t('plans.intro')}>{add}</EmptyState>

  return <div className="space-y-3">
    {add}
    {list.data.map(plan => <article key={plan.id} className={panel + ' grid items-center gap-3 md:grid-cols-[2fr_3fr_auto]'}>
      <div>
        <h2 className="font-semibold text-base"><Link className="phone-link underline" to={`/plate-plans/${plan.id}`}>{plan.name}</Link></h2>
        <p>{plan.printer_available ? fleet.data?.find(p => p.id === plan.printer_id)?.name ?? plan.printer_model : t('plans.rebuildForPrinter')}</p>
      </div>
      <div>
        <p>{t('library.plates')} · {plan.layout.length} <span className="ml-3">{t('plans.copies')} · {plan.items.reduce((sum, item) => sum + item.count, 0)}</span></p>
        <p>{t('plans.sliced', { done: plan.layout.filter(p => p.sliced_print_file_id).length, total: plan.layout.length })}</p>
        <p className="text-[var(--brand-text-secondary)]">{t('plans.changed', { date: formatDate(plan.updated_at, formatLocale) })}</p>
      </div>
      <Button variant="secondary" onClick={() => { remove.reset(); setDeleting(plan) }}>{t('common.delete')}</Button>
    </article>)}
    {deleting && <ConfirmModal open title={t('plans.delete')} message={t('plans.confirm', { name: deleting.name })}
      confirmText={t('common.delete')} pending={remove.isPending} onConfirm={() => remove.mutate(deleting.id)} onCancel={() => setDeleting(undefined)}>
      {remove.error && <Refusal error={remove.error} />}
    </ConfirmModal>}
  </div>
}

function layoutPlate(plate: Plate, plan: PlatePlan) {
  const items = new Map(plan.items.map(item => [`${item.print_file_id}:${item.object}`, item]))
  const font = plan.bed_x_mm / 24
  const charWidth = .6 * font
  const placed: { left: number; right: number; top: number; bottom: number }[] = []
  const rows = plate.placements.map((part, index) => {
    const { key, copy, rotated, x, y, w, d } = part
    const item = items.get(key)
    const number = index + 1
    const top = plan.bed_y_mm - y - d
    const copyLabel = `#${copy}${rotated ? ' ↻' : ''}`
    const row = { ...part, item, number, top, copyLabel }
    const limit = Math.floor(w / charWidth)
    if (d >= 2.6 * font && limit >= Math.max(4, copyLabel.length)) {
      placed.push({ left: x, right: x + w, top, bottom: top + d })
      const name = item.name.length > limit ? item.name.slice(0, limit - 1) + '…' : item.name
      return { ...row, label: { x: x + w / 2, y: top + d / 2, name } }
    }

    const halfWidth = String(number).length * charWidth / 2 + font / 6
    const halfHeight = font / 2 + font / 6
    const cx = Math.max(halfWidth, Math.min(x + w / 2, plan.bed_x_mm - halfWidth))
    const cy = Math.max(halfHeight, Math.min(top + d / 2, plan.bed_y_mm - halfHeight))
    const box = { left: cx - halfWidth, right: cx + halfWidth, top: cy - halfHeight, bottom: cy + halfHeight }
    const overlaps = placed.some(b => box.left < b.right && box.right > b.left && box.top < b.bottom && box.bottom > b.top)
    if (!overlaps) placed.push(box)
    return { ...row, label: overlaps ? null : { x: cx, y: cy, name: null } }
  })
  return { font, rows }
}

function Layout({ plate, plan }: { plate: Plate; plan: PlatePlan }) {
  const { t } = useTranslation()
  const { font, rows } = layoutPlate(plate, plan)
  const title = t('library.plate_number', { number: plate.plate })
  return <div className="grid items-start gap-4 lg:grid-cols-2">
    <svg role="img" aria-label={title} viewBox={`0 0 ${plan.bed_x_mm} ${plan.bed_y_mm}`}
      className="mx-auto w-full max-w-md border border-[var(--brand-card-border)] bg-[var(--brand-surface)]">
      {rows.map(({ key, copy, item, copyLabel, x, top, w, d, number }) => <g key={key + ':' + copy}>
        <title>{`${number}. ${item.name} ${copyLabel}`}</title>
        <rect x={x} y={top} width={w} height={d} fill="var(--brand-primary)" fillOpacity=".18" stroke="var(--brand-primary)" vectorEffect="non-scaling-stroke" />
      </g>)}
      <g pointerEvents="none" textAnchor="middle" fill="var(--brand-text-primary)">
        {rows.map(({ number, label, copyLabel }) => {
          if (!label) return null
          const { x, y, name } = label
          return name !== null ? <text key={number} fontSize={font}>
            <tspan x={x} y={y - font * .1}>{name}</tspan>
            <tspan x={x} y={y + font}>{copyLabel}</tspan>
          </text> : <text key={number} x={x} y={y} dominantBaseline="central" fontSize={font}
            paintOrder="stroke" stroke="var(--brand-surface)" strokeWidth={font / 6} strokeLinejoin="round">{number}</text>
        })}
      </g>
    </svg>
    <table className="w-full table-fixed text-left text-sm" aria-label={title}>
      <thead><tr>
        <th scope="col" className="w-1/2">{t('plans.object')}</th>
        <th scope="col">{t('plans.copy')}</th>
        <th scope="col">{t('plans.rotated')}</th>
      </tr></thead>
      <tbody>{rows.map(({ key, copy, item, rotated, number }) => <tr key={key + ':' + copy} className="border-t border-[var(--brand-card-border)]">
        <td className="py-2 pr-2">
          <span className="text-[var(--brand-text-secondary)]">{number}.</span> {item.name}
          {!item.available && <strong className="block">{t('plans.deleted')}</strong>}
        </td>
        <td>{copy}</td><td>{rotated ? t('common.yes') : t('common.no')}</td>
      </tr>)}</tbody>
    </table>
  </div>
}

type ActionsProps = { plan: PlatePlan; plate: Plate; missing: boolean; saved: (plan: PlatePlan) => void; reload: () => void }

function PlateActions({ plan, plate, missing, saved, reload }: ActionsProps) {
  const { t } = useTranslation()
  const [picking, setPicking] = useState(false)
  const { plate: n, sliced_print_file_id: id } = plate
  const file = useQuery({ queryKey: ['print-file', id], queryFn: () => printFiles.get(id), enabled: !!id, refetchInterval: false })
  const download = useMutation({ mutationFn: () => platePlans.download(plan, n) })
  const tie = useMutation({
    mutationKey: ['plate-plan', plan.id, 'tie'],
    mutationFn: (fileId: number | null) => platePlans.tie(plan, n, fileId),
    onSuccess: updated => { setPicking(false); saved(updated) },
  })
  return <div className="space-y-2">
    <div className="flex flex-wrap items-center gap-3">
      {!missing && <Button icon={Download} loading={download.isPending} onClick={() => download.mutate()}>{t('plans.download')}</Button>}
      {id ? <>
        <span>{file.data ? displayName(file.data, t('common.unnamed_print')) : '#' + id}</span>
        <Button variant="secondary" loading={tie.isPending} onClick={() => tie.mutate(null)}>{t('plans.untie')}</Button>
        {plan.printer_available && plan.printer_id && canDo('jobs.create') && canDo('upload.schedule') &&
          <Link className="underline py-2" to={`/models?scheduleFile=${id}&printer=${plan.printer_id}`}>{t('plans.queue')}</Link>}
      </> : plan.printer_available && <Button variant="secondary" disabled={tie.isPending} onClick={() => { tie.reset(); setPicking(!picking) }}>
        {picking ? t('common.cancel') : t('plans.tie')}
      </Button>}
    </div>
    {file.error && <Refusal error={file.error} retry={file.refetch} />}
    {plan.printer_available && picking && !id && <LibraryPicker disabled={tie.isPending} onPick={f => tie.mutate(f.id)} />}
    {tie.error && <Refusal error={tie.error} reload={reload} retry={() => tie.mutate(tie.variables)} />}
    {download.error && <Refusal error={download.error} reload={reload} retry={() => download.mutate()} />}
  </div>
}

function PlanDetail({ id }: { id: string }) {
  const { t, formatLocale } = useTranslation()
  const client = useQueryClient()
  const [editing, setEditing] = useState<PlatePlan>()
  const pendingTies = useIsMutating({ mutationKey: ['plate-plan', id, 'tie'] })
  const detail = useQuery({ queryKey: ['plate-plan', id], queryFn: () => platePlans.get(id), staleTime: 0, enabled: !editing })
  const plan = detail.data
  const saved = (updated: PlatePlan) => {
    client.setQueryData(['plate-plan', id], updated)
    client.invalidateQueries({ queryKey: ['plate-plans'] })
  }
  const reload = async () => {
    const result = await detail.refetch()
    if (result.isSuccess) setEditing(undefined)
  }
  if (editing) return <>
    {detail.error && <Refusal error={detail.error} retry={reload} />}
    <PlatePlanForm plan={editing} saved={updated => { saved(updated); setEditing(undefined) }} cancel={() => setEditing(undefined)} reload={reload} />
  </>
  if (detail.error) return <Refusal error={detail.error} retry={reload} />
  if (!plan) return <p role="status">{t('common.loading')}</p>

  const missing = plan.items.some(i => !i.available)
  const sizes = new Intl.NumberFormat(formatLocale, { maximumFractionDigits: 1 })
  return <div className="space-y-4">
    <div className="flex flex-wrap items-center gap-3">
      <div className="mr-auto">
        <h2 className="text-lg font-semibold">{plan.name}</h2>
        <p>{plan.printer_available ? plan.printer_model : t('plans.rebuildForPrinter')} · {t('plans.size', { size: [plan.bed_x_mm, plan.bed_y_mm].map(sizes.format).join(' × ') })}</p>
      </div>
      <Button variant="secondary" onClick={() => reload()} disabled={detail.isFetching}>{t('common.refresh')}</Button>
      <Button disabled={pendingTies > 0} onClick={() => setEditing(plan)}>{missing ? t('plans.rebuild') : t('plans.edit')}</Button>
    </div>
    {plan.layout.map(plate => <section key={plate.plate} className={panel + ' space-y-4'}>
      <h3 className="font-semibold">{t('library.plate_number', { number: plate.plate })}</h3>
      <Layout plate={plate} plan={plan} />
      <PlateActions key={plan.updated_at} plan={plan} plate={plate} missing={missing} saved={saved} reload={reload} />
    </section>)}
    <ol className="list-decimal space-y-1 pl-5 text-[var(--brand-text-secondary)]">
      <li>{t('plans.step1')}</li>
      <li>{t('plans.step2')}</li>
      <li>{t('plans.step3')}</li>
      {plan.printer_available && <>
        <li>{t('plans.step4', { prefix: projectName(plan, 1) })}</li>
        <li>{t('plans.step5')}</li>
      </>}
    </ol>
  </div>
}

export default function PlatePlans() {
  const { t } = useTranslation()
  const { id } = useParams()
  const [creating, setCreating] = useState(false)
  const navigate = useNavigate()
  const client = useQueryClient()
  if (!canDo('plate_plans.manage')) return <Navigate to="/" replace />
  return <div className="mx-auto max-w-5xl p-4 text-sm text-[var(--brand-text-primary)] [overflow-wrap:anywhere] md:p-6">
    <header className="mb-5">
      {id && <Link className="inline-block py-2 underline" to="/plate-plans">{t('common.back')}</Link>}
      <h1 className="flex flex-wrap items-center gap-2 font-display text-xl font-semibold">
        {t('nav.plate_plans')}{' '}
        <span className="rounded-full border border-[var(--brand-card-border)] bg-[var(--brand-surface)] px-2 py-0.5 text-xs">{t('support.experimental')}</span>
      </h1>
      <p className="mt-1 text-[var(--brand-text-secondary)]">{t('plans.warning')}</p>
    </header>
    {id ? <PlanDetail key={id} id={id} /> : creating ? <PlatePlanForm cancel={() => setCreating(false)} saved={plan => {
      client.setQueryData(['plate-plan', plan.id], plan)
      client.invalidateQueries({ queryKey: ['plate-plans'] })
      setCreating(false)
      navigate(`/plate-plans/${plan.id}`)
    }} /> : <PlanList create={() => setCreating(true)} />}
  </div>
}
