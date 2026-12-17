import { healthLabel, maintenanceStateLabel, recipeStateLabel, timelineEventLabel } from './jobUtils'
import { outputLabel } from '../orders/orderValues'
import { useTranslation } from '../../contexts/I18nContext'
import { displayName } from '../../utils/displayName'
import MaintenanceBanner from '../printers/MaintenanceBanner'
import StartNextPanel from '../printers/StartNextPanel'
import { useState } from 'react'
import type { CompletionSummary as Summary } from '../../api/jobCompletion'
import { canDo } from '../../permissions'
import ProductionBatches from '../orders/ProductionBatches'

export default function CompletionSummary({summary}:{summary:Summary}) {
  const { t } = useTranslation()
  const [expanded,setExpanded]=useState(false),[counting,setCounting]=useState(false)
  return <section className="mt-3 space-y-3 text-sm">
    <button type="button" aria-expanded={expanded} onClick={()=>setExpanded(v=>!v)}>{t('summary.title', { id: summary.job_id })}</button>
    {expanded&&<div className="space-y-3 break-words">
      <p>{summary.printer} · {displayName(summary, t('common.unnamed_print'))} · {summary.actual_print_seconds===null?t('summary.unknown'):t('summary.time', { minutes: Math.round(summary.actual_print_seconds/60) })}</p>
      <p>{summary.recipe_state==='matched'?summary.product.join(t.locale === 'ja' ? '、' : ', '):recipeStateLabel(summary.recipe_state, t)}</p>
      <ul>{summary.expected_outputs.map(o=><li key={`${o.product_id}-${o.kind}`}>{o.expected} {o.product_name} ({outputLabel(o.kind,t)})</li>)}</ul>
      {summary.maintenance && summary.maintenance.state !== 'ok' && <p role="status">{t('summary.maintenance', { state: maintenanceStateLabel(summary.maintenance.state, t), note: summary.maintenance.note ?? '' })}</p>}
      <p>{t('summary.health', { health: healthLabel(summary.health, t) })}</p>
      <ul>{summary.health_events.map((e,i)=><li key={i}>{t.locale === 'en' ? e.kind : timelineEventLabel(e.kind, t)}{e.code?` · ${e.code}`:''}</li>)}</ul>
      <p>{t('summary.clear')}</p>
      {!summary.inspection_available&&<p>{t('summary.unavailable', { reason: recipeStateLabel(summary.inspection_unavailable_reason ?? '', t) })}</p>}
      {summary.square_projection.length?summary.square_projection.map(p=><p key={p.product_id}>{p.quantity===null?t('summary.square'):t('summary.projected', { quantity: p.quantity })}</p>):<p>{t('summary.square')}</p>}
      <a href={`/products?inspect=${summary.job_id}`}>{t('summary.open')}</a>
      {summary.inspection_available&&canDo('products.inspections')&&<button type="button" aria-expanded={counting} onClick={()=>setCounting(v=>!v)}>{t('summary.record')}</button>}
      {counting&&<ProductionBatches products={[]} inspectJobId={summary.job_id}/>}
      <p>{summary.bed_line}</p>
      {summary.printer_id && <StartNextPanel printerId={summary.printer_id} active={expanded}><MaintenanceBanner printerId={summary.printer_id} /></StartNextPanel>}
    </div>}
  </section>
}
