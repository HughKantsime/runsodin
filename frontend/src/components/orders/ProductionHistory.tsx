import type {ApiError} from '../../api/client'
import ReviewStockAddition, {OutputSummary} from './ReviewStockAddition'
import { useTranslation } from '../../contexts/I18nContext'
import {canDo, getCurrentUser} from '../../permissions'
import SettleStockAddition from './SettleStockAddition'
import MissedPieces from './MissedPieces'
import {CountSummary} from './InspectionDetails'
import Modal from '../ui/Modal'
import {useEffect, useRef, useState} from 'react'
import {Inspection, InspectionHistory, productionHistory, RecoveryCheck, SettlementItem, StockAddition} from '../../api/production'


export default function ProductionHistory({operator,admin=false,products=[],refreshKey=0}:{operator:boolean;admin?:boolean;products?:{id:number;name:string}[];refreshKey?:number}) {
  const { t } = useTranslation()
  const additionLabels: Record<StockAddition['state'], string> = {
    prepared:t('addition.prepared_not_sent'), unknown:t('addition.unknown_outcome'), confirmed:t('addition.confirmed'),
    withdrawn_baseline:t('addition.withdrawn_into_baseline'), settled_applied:t('addition.settled_square_has_it'),
    settled_not_applied:t('addition.settled_manual'),
  }
  const [settling,setSettling]=useState<{id:string;items:SettlementItem[]}|null>(null)
  const user=getCurrentUser()
  const canSettle=admin && (canDo('products.square_settle') || (user?.role==='admin' && user.group_id===null))
  const canReview=admin && (canDo('products.square_manage') || (user?.role==='admin' && user.group_id===null))
  const [reviewing,setReviewing]=useState<{id:string;outputs:Inspection['outputs']}|null>(null)
  const [focusId,setFocusId]=useState<string|null>(null)
  const reviewResult=useRef<HTMLParagraphElement>(null)
  const reload=useRef<HTMLButtonElement>(null)
  const [editing,setEditing]=useState<string|null>(null)
  const [open,setOpen]=useState(false),[busy,setBusy]=useState(false),[error,setError]=useState('')
  const [query,setQuery]=useState(''),[filter,setFilter]=useState(''),[applied,setApplied]=useState({query:'',state:''})
  const [history,setHistory]=useState<InspectionHistory|null>(null),[checks,setChecks]=useState<Record<string,RecoveryCheck>>({})
  const [notice,setNotice]=useState<RecoveryCheck|null>(null)
  const [confirm,setConfirm]=useState<{id:string;check:RecoveryCheck}|null>(null)
  const button='rounded-md border border-[var(--brand-card-border)] px-3 py-2 text-sm disabled:opacity-50'
  const input='min-w-0 w-full rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-content-bg)] px-3 py-2'
  useEffect(()=>{
    if(!focusId || busy) return
    // A withdrawal can remove the row from the current search.
    const target=reviewResult.current ?? reload.current
    target?.focus()
    setFocusId(null)
  },[focusId,busy])
  const run=async(fn:()=>Promise<unknown>)=>{setBusy(true);setError('');try{await fn()}catch(e){setError(e instanceof Error?e.message:t('addition.could_not_load_inspection_history'))}finally{setBusy(false)}}
  const load=async(q:string,state:string)=>{const next=await productionHistory.read(0,q,state);setHistory(next);setApplied({query:q,state});setChecks({});setNotice(null);return next}
  const clearReview=(id:string)=>setChecks(old=>old[id]?.readiness==='manual_review'
    ? {...old,[id]:{...old[id],readiness:'blocked',settlement_available:false,message:''}}
    : old)
  const send=async({id,check}:{id:string;check:RecoveryCheck})=>{
    setConfirm(null)
    try {
      const answer=await productionHistory.send(id)
      setChecks(old=>({...old,[id]:answer}))
    } catch (failure) {
      const error=failure as ApiError
      if(error?.status!==409 || typeof error.detail!=='string' || !error.detail.startsWith('baseline_review')) throw failure
      setChecks(old=>({...old,[id]:{...check,readiness:'blocked',message:'baseline_review',preview:undefined}}))
    }
  }
  const refresh=useRef<()=>void>(()=>{})
  refresh.current=()=>{if(open)void run(()=>load(applied.query,applied.state))}
  useEffect(()=>{refresh.current()},[refreshKey])
  return <section className="space-y-3 border-t border-[var(--brand-card-border)] pt-3">
    <button type="button" className={button} disabled={busy} aria-expanded={open} onClick={()=>{setOpen(!open);if(!open)void run(()=>load(query,filter))}}>{t('addition.inspection_history_and_square_recovery')}</button>
    {open&&<div className="space-y-3" aria-busy={busy}>
      <p className="text-sm">{t('addition.warning')}</p>
      {busy&&<p role="status">{t('assortment.checking')}</p>}{error&&<p role="alert" className="break-words text-red-400">{error}</p>}
      {notice&&notice.readiness!=='reviewed'&&<div role="status" className="space-y-1 text-sm"><p>{notice.message}</p>{notice.state==='settled_not_applied'&&notice.items?.map((item,i)=><p key={i}>{t('addition.add_at_in_square_yourself', { quantity: item.quantity, product: item.product, location: item.location })}</p>)}</div>}
      <form className="grid gap-3 sm:grid-cols-2" onSubmit={e=>{e.preventDefault();void run(()=>load(query,filter))}}>
        <label className="text-sm">{t('addition.search_inspections')}<input aria-label={t('addition.search_inspections')} className={input} maxLength={100} value={query} disabled={busy} placeholder={t('addition.product_recipe_job_counter_or')} onChange={e=>setQuery(e.target.value)}/></label>
        <label className="text-sm">{t('addition.square_addition_status')}<select aria-label={t('addition.square_addition_status')} className={input} value={filter} disabled={busy} onChange={e=>setFilter(e.target.value)}><option value="">{t('addition.all_inspections')}</option><option value="prepared">{t('addition.prepared')}</option><option value="unknown">{t('addition.unknown_outcome')}</option><option value="confirmed">{t('addition.confirmed')}</option><option value="settled">{t('addition.settled')}</option><option value="in_baseline">{t('missed.counted_in_baseline')}</option><option value="withdrawn_baseline">{t('addition.withdrawn_into_baseline')}</option></select></label>
        <button ref={reload} className={button} disabled={busy} type="submit">{t('addition.search_or_reload_history')}</button>
      </form>
      {history?.receipts.length===0&&<p>{t('addition.no_inspections_match_this_search')}</p>}
      {history?.receipts.map(r=>{
        const addition=history.additions.find(a=>a.receipt_id===r.id),check=addition?checks[addition.id]:undefined,status=check?.state??addition?.state
        const actor=check?.settled_by??addition?.settled_by,date=check?.settled_at??addition?.settled_at
        const settlementItems=check?.items
        return <article key={r.id} className="space-y-2 rounded-md border border-[var(--brand-card-border)] p-3 text-sm break-words">
          <h3 className="font-medium">{r.recipe_name} · {r.kind==='assembly'?t('addition.assembly_receipt'):r.print_job_id?t('addition.owner_attested_outside_print', { print_job_id: r.print_job_id }):t('addition.job',{id:r.job_id})}</h3><p>{new Date(r.occurred_at).toLocaleString()}</p>
          {r.supplement_of && <p>{t('addition.additional_pieces_for_receipt', { supplement_of: r.supplement_of })}</p>}
          <CountSummary {...r}/>
          <OutputSummary outputs={r.outputs}/>
          <p>{t('addition.receipt')} <span className="font-mono break-all">{r.id}</span></p>
          {operator && r.job_id && r.recipe_id && !r.supplement_of && !r.has_supplement && r.can_supplement!==false && r.outputs.length<8 &&
            (editing===r.id ? <MissedPieces receipt={r} admin={admin} products={products} close={()=>setEditing(null)}
              saved={()=>{setEditing(null);void run(()=>load(applied.query,applied.state))}}/> :
              <button className={button} type="button" onClick={()=>setEditing(r.id)}>{t('missed.add_pieces_missed_at_inspection')}</button>)}
          {'unit_description' in r ? <p>{t('addition.component_inspection_accepted_rejected', { unit_description: r.unit_description, accepted: r.accepted, rejected: r.rejected })}</p>
            : !addition || !status ? <p>{r.stock_status==='in_baseline'?t('addition.counted_in_baseline_no_square'):r.stock_status==='no_sellable_output'?t('addition.no_sellable_output_no_square'):t('addition.no_linked_addition_found_retain')}</p> : <>
            <p ref={focusId===addition.id && status==='withdrawn_baseline'?reviewResult:null} tabIndex={-1}>Square: {additionLabels[status]}{actor&&date&&t('addition.actor',{actor,date:new Date(date).toLocaleString()})} {t('addition.attempts', { value: check?.attempts??addition.attempts })}</p>
            {status==='unknown'&&<p>{t('addition.do_not_recreate_or_resend')}</p>}
            {!check&&notice?.id===addition.id&&notice.readiness==='reviewed'&&<p ref={focusId===addition.id?reviewResult:null} tabIndex={-1} role="status">{t('addition.review_recorded')}</p>}
            {check?.readiness==='blocked'&&check.message==='baseline_review' ? <>
              <p role="status">{t('addition.waiting_for_review')}</p>
              {canReview ? <button className={button} disabled={busy} type="button" onClick={()=>setReviewing({id:addition.id,outputs:r.outputs})}>{t('addition.review')}</button>
                : <p>{t('addition.admin_review_required')}</p>}
            </> : check?.message&&<p role="status">{check.message}</p>}
            {operator&&(status==='unknown'||status==='prepared')&&<button className={button} disabled={busy} type="button" onClick={()=>void run(async()=>{clearReview(addition.id);const answer=await productionHistory.check(addition.id);setChecks(old=>({...old,[addition.id]:answer}))})}>{status==='unknown'?t('addition.check_square_history'):t('addition.check_saved_destination')}</button>}
            {canSettle&&status==='unknown'&&check?.readiness==='manual_review'&&check.settlement_available&&!!settlementItems?.length&&
              <button className={button} disabled={busy} type="button" onClick={()=>setSettling({id:addition.id,items:settlementItems})}>{t('addition.settle')}</button>}
            {check?.state==='settled_not_applied'&&check.items?.map((item,i)=><p key={i}>{t('addition.add_at_in_square_yourself', { quantity: item.quantity, product: item.product, location: item.location })}</p>)}
            {operator&&status==='prepared'&&history.square_writes_enabled&&<button className={button} disabled={busy} type="button" onClick={()=>void run(async()=>{
              const answer=await productionHistory.check(addition.id);setChecks(old=>({...old,[addition.id]:answer}));
              if(answer.readiness==='checks_passed'&&answer.square_writes_enabled&&answer.preview?.length)setConfirm({id:addition.id,check:answer})
            })}>{t('addition.send')}</button>}
          </>}
        </article>
      })}
      {reviewing&&<ReviewStockAddition {...reviewing} close={()=>setReviewing(null)} saved={result=>{
        setReviewing(null)
        setFocusId(result.id)
        if(result.state==='withdrawn_baseline'){
          setChecks(old=>({...old,[result.id]:{...result,message:''}}))
          void run(()=>load(applied.query,applied.state))
        }else{
          setChecks(old=>{const next={...old};delete next[result.id];return next})
          setNotice(result)
        }
      }}/>}
      {settling&&<SettleStockAddition items={settling.items} close={()=>setSettling(null)} submit={statement=>void run(async()=>{
        const id=settling.id
        setSettling(null)
        try {
          const answer=await productionHistory.settle(id,statement)
          const next=await load(applied.query,applied.state).catch(()=>null)
          if (!next) setChecks(old=>({...old,[id]:answer}))
          else if (next.additions.some(a=>a.id===id)) setChecks({[id]:answer})
          else setNotice(answer)
        } catch (failure) {
          // A refused statement can still mean Square confirmed the addition.
          clearReview(id)
          await load(applied.query,applied.state).catch(()=>undefined)
          throw failure
        }
      })}/>}
      {confirm&&<Modal isOpen onClose={()=>setConfirm(null)} title={t('addition.confirm_square_stock_addition')}><div className="space-y-3 break-words">
        {confirm.check.preview?.map((p,i)=><p key={i}>{t('addition.send_to_current_square_count', { product: p.product, quantity: p.quantity, location: p.location, location_id: p.location_id, last: p.current_count??t('common.unknown') })}</p>)}
        <p>{t('addition.this_sends_one_saved_addition')}</p>
        <button className={button} disabled={busy} onClick={()=>setConfirm(null)}>{t('common.cancel')}</button>
        <button className={button} disabled={busy} onClick={()=>void run(()=>send(confirm))}>{t('addition.confirm_send')}</button>
      </div></Modal>}
      {history?.next_offset!=null&&<button className={button} disabled={busy} type="button" onClick={()=>void run(async()=>{const page=await productionHistory.read(history.next_offset!,applied.query,applied.state);setHistory(old=>old?{receipts:[...old.receipts,...page.receipts],additions:[...old.additions,...page.additions],next_offset:page.next_offset,square_writes_enabled:page.square_writes_enabled}:page)})}>{t('addition.load_older_inspections')}</button>}
    </div>}
  </section>
}
