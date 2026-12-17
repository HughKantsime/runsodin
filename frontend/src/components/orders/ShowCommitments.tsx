import { commitmentLabel } from './orderValues'
import { useTranslation } from '../../contexts/I18nContext'
import {useState} from 'react'
import {showFulfillment,ShowCommitments as Commitments} from '../../api/showFulfillment'
export default function ShowCommitments({onOpen}:{onOpen:(id:number)=>void}){
  const { t } = useTranslation()
 const [open,setOpen]=useState(false),[busy,setBusy]=useState(false),[error,setError]=useState(''),[state,setState]=useState<Commitments|null>(null)
 const load=async(offset=0)=>{setBusy(true);setError('');try{const page=await showFulfillment.commitments(offset);setState(old=>offset&&old?{...page,orders:[...old.orders,...page.orders]}:page)}catch{setError(t('commitment.could_not_read_show_commitments'))}finally{setBusy(false)}}
 return <section className="mb-4 space-y-3 rounded-md border border-[var(--brand-card-border)] p-4">
  <button type="button" disabled={busy} aria-expanded={open} onClick={()=>{setOpen(!open);if(!open)void load()}}>{t('commitment.paid_show_commitments')}</button>
  {open&&<div className="space-y-2 text-sm" aria-busy={busy}><p>{t('commitment.paid_customer_commitments_precede_routine')}</p>{error&&<p role="alert">{error}</p>}<button type="button" disabled={busy} onClick={()=>void load()}>{t('commitment.reload_commitments')}</button>
   {state?.orders.length===0&&<p>{t('commitment.no_enrolled_commitments_on_this')}</p>}
   {state?.orders.map(o=><article key={o.order_id} className="space-y-1 border-t border-[var(--brand-card-border)] pt-2"><button type="button" className="text-[var(--brand-primary)]" onClick={()=>onOpen(o.order_id)}>{t('order.title', { value: o.order_number||o.order_id })}</button><p>{t('commitment.remaining', { value: t.locale==='en'?o.state.replace(/_/g,' '):commitmentLabel(o.state,t), dispatch_by: o.dispatch_by, count: o.production_remaining })}</p>{o.overdue&&<p>{t('commitment.promised_date_has_passed_review')}</p>}</article>)}
   {state?.next_offset!=null&&<button type="button" disabled={busy} onClick={()=>void load(state.next_offset!)}>{t('commitment.check_older_open_orders')}</button>}
  </div>}
 </section>
}
