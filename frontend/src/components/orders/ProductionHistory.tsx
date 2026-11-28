import {canDo, getCurrentUser} from '../../permissions'
import SettleStockAddition from './SettleStockAddition'
import MissedPieces from './MissedPieces'
import {CountSummary} from './InspectionDetails'
import Modal from '../ui/Modal'
import {useEffect, useRef, useState} from 'react'
import {InspectionHistory, productionHistory, RecoveryCheck, SettlementItem, StockAddition} from '../../api/production'

const additionLabels: Record<StockAddition['state'], string> = {
  prepared:'Prepared, not sent', unknown:'Unknown outcome', confirmed:'Confirmed',
  withdrawn_baseline:'Withdrawn into baseline', settled_applied:'Settled: Square has it',
  settled_not_applied:'Settled: not in Square; add units in Square by hand',
}

export default function ProductionHistory({operator,admin=false,products=[],refreshKey=0}:{operator:boolean;admin?:boolean;products?:{id:number;name:string}[];refreshKey?:number}) {
  const [settling,setSettling]=useState<{id:string;items:SettlementItem[]}|null>(null)
  const user=getCurrentUser()
  const canSettle=admin && (canDo('products.square_settle') || (user?.role==='admin' && user.group_id===null))
  const [editing,setEditing]=useState<string|null>(null)
  const [open,setOpen]=useState(false),[busy,setBusy]=useState(false),[error,setError]=useState('')
  const [query,setQuery]=useState(''),[filter,setFilter]=useState(''),[applied,setApplied]=useState({query:'',state:''})
  const [history,setHistory]=useState<InspectionHistory|null>(null),[checks,setChecks]=useState<Record<string,RecoveryCheck>>({})
  const [notice,setNotice]=useState<RecoveryCheck|null>(null)
  const [confirm,setConfirm]=useState<{id:string;check:RecoveryCheck}|null>(null)
  const button='rounded-md border border-[var(--brand-card-border)] px-3 py-2 text-sm disabled:opacity-50'
  const input='min-w-0 w-full rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-content-bg)] px-3 py-2'
  const run=async(fn:()=>Promise<unknown>)=>{setBusy(true);setError('');try{await fn()}catch(e){setError(e instanceof Error?e.message:'Could not load inspection history.')}finally{setBusy(false)}}
  const load=async(q:string,state:string)=>{const next=await productionHistory.read(0,q,state);setHistory(next);setApplied({query:q,state});setChecks({});setNotice(null);return next}
  const clearReview=(id:string)=>setChecks(old=>old[id]
    ? {...old,[id]:{...old[id],readiness:'blocked',settlement_available:false,message:''}}
    : old)
  const refresh=useRef<()=>void>(()=>{})
  refresh.current=()=>{if(open)void run(()=>load(applied.query,applied.state))}
  useEffect(()=>{refresh.current()},[refreshKey])
  return <section className="space-y-3 border-t border-[var(--brand-card-border)] pt-3">
    <button type="button" className={button} disabled={busy} aria-expanded={open} onClick={()=>{setOpen(!open);if(!open)void run(()=>load(query,filter))}}>Inspection history and Square recovery</button>
    {open&&<div className="space-y-3" aria-busy={busy}>
      <p className="text-sm">Send each prepared addition only after checking and confirming its destination. Checks read Square and can confirm an uncertain addition only when its exact adjustment history matches. An uncertain outcome is never treated as a failed send.</p>
      {busy&&<p role="status">Checking…</p>}{error&&<p role="alert" className="break-words text-red-400">{error}</p>}
      {notice&&<div role="status" className="space-y-1 text-sm"><p>{notice.message}</p>{notice.state==='settled_not_applied'&&notice.items?.map((item,i)=><p key={i}>Add {item.quantity} × {item.product} at {item.location} in Square yourself.</p>)}</div>}
      <form className="grid gap-3 sm:grid-cols-2" onSubmit={e=>{e.preventDefault();void run(()=>load(query,filter))}}>
        <label className="text-sm">Search inspections<input aria-label="Search inspections" className={input} maxLength={100} value={query} disabled={busy} placeholder="Product, recipe, job, counter or note" onChange={e=>setQuery(e.target.value)}/></label>
        <label className="text-sm">Square addition status<select aria-label="Square addition status" className={input} value={filter} disabled={busy} onChange={e=>setFilter(e.target.value)}><option value="">All inspections</option><option value="prepared">Prepared</option><option value="unknown">Unknown outcome</option><option value="confirmed">Confirmed</option><option value="settled">Settled</option><option value="in_baseline">Counted in baseline</option><option value="withdrawn_baseline">Withdrawn into baseline</option></select></label>
        <button className={button} disabled={busy} type="submit">Search or reload history</button>
      </form>
      {history?.receipts.length===0&&<p>No inspections match this search.</p>}
      {history?.receipts.map(r=>{
        const addition=history.additions.find(a=>a.receipt_id===r.id),check=addition?checks[addition.id]:undefined,status=check?.state??addition?.state
        const actor=check?.settled_by??addition?.settled_by,date=check?.settled_at??addition?.settled_at
        const settlementItems=check?.items
        return <article key={r.id} className="space-y-2 rounded-md border border-[var(--brand-card-border)] p-3 text-sm break-words">
          <h3 className="font-medium">{r.recipe_name} · {r.kind==='assembly'?'Assembly receipt':r.print_job_id?`Owner-attested outside print ${r.print_job_id}`:`job ${r.job_id}`}</h3><p>{new Date(r.occurred_at).toLocaleString()}</p>
          {r.supplement_of && <p>Additional pieces for receipt {r.supplement_of}</p>}
          <CountSummary {...r}/>
          {r.outputs.map(o=><p key={`${o.product_id}-${o.kind}`}>{o.product_name} ({o.kind}): {o.accepted} accepted, {o.rejected} rejected{o.disposition==='in_baseline'?' · Counted in baseline':o.send_quantity!==undefined?` · ${o.send_quantity} to send`:''}</p>)}
          <p>Receipt: <span className="font-mono break-all">{r.id}</span></p>
          {operator && r.job_id && r.recipe_id && !r.supplement_of && !r.has_supplement && r.can_supplement!==false && r.outputs.length<8 &&
            (editing===r.id ? <MissedPieces receipt={r} admin={admin} products={products} close={()=>setEditing(null)}
              saved={()=>{setEditing(null);void run(()=>load(applied.query,applied.state))}}/> :
              <button className={button} type="button" onClick={()=>setEditing(r.id)}>Add pieces missed at inspection</button>)}
          {'unit_description' in r ? <p>Component inspection · {r.unit_description}: {r.accepted} accepted, {r.rejected} rejected</p>
            : !addition || !status ? <p>{r.stock_status==='in_baseline'?'Counted in baseline; no Square addition.':r.stock_status==='no_sellable_output'?'No sellable output; no Square addition.':'No linked addition found. Retain this receipt for review.'}</p> : <>
            <p>Square: {additionLabels[status]}{actor&&date&&` (by ${actor}, ${new Date(date).toLocaleString()})`} · attempts {check?.attempts??addition.attempts}</p>
            {status==='unknown'&&<p>Do not recreate or resend this addition. Review the exact Square history first.</p>}
            {check?.message&&<p role="status">{check.message}</p>}
            {operator&&(status==='unknown'||status==='prepared')&&<button className={button} disabled={busy} type="button" onClick={()=>void run(async()=>{clearReview(addition.id);const answer=await productionHistory.check(addition.id);setChecks(old=>({...old,[addition.id]:answer}))})}>{status==='unknown'?'Check Square history':'Check saved destination'}</button>}
            {canSettle&&status==='unknown'&&check?.readiness==='manual_review'&&check.settlement_available&&!!settlementItems?.length&&
              <button className={button} disabled={busy} type="button" onClick={()=>setSettling({id:addition.id,items:settlementItems})}>Settle</button>}
            {check?.state==='settled_not_applied'&&check.items?.map((item,i)=><p key={i}>Add {item.quantity} × {item.product} at {item.location} in Square yourself.</p>)}
            {operator&&status==='prepared'&&history.square_writes_enabled&&<button className={button} disabled={busy} type="button" onClick={()=>void run(async()=>{
              const answer=await productionHistory.check(addition.id);setChecks(old=>({...old,[addition.id]:answer}));
              if(answer.readiness==='checks_passed'&&answer.square_writes_enabled&&answer.preview?.length)setConfirm({id:addition.id,check:answer})
            })}>Send</button>}
          </>}
        </article>
      })}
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
      {confirm&&<Modal isOpen onClose={()=>setConfirm(null)} title="Confirm Square stock addition"><div className="space-y-3 break-words">
        {confirm.check.preview?.map((p,i)=><p key={i}>{p.product}: send {p.quantity} to {p.location} ({p.location_id}). Current Square count: {p.current_count??'Unknown'}.</p>)}
        <p>This sends one saved addition. An unknown outcome requires manual review and cannot be resent.</p>
        <button className={button} disabled={busy} onClick={()=>setConfirm(null)}>Cancel</button>
        <button className={button} disabled={busy} onClick={()=>void run(async()=>{const id=confirm.id;setConfirm(null);const answer=await productionHistory.send(id);setChecks(old=>({...old,[id]:answer}))})}>Confirm send</button>
      </div></Modal>}
      {history?.next_offset!=null&&<button className={button} disabled={busy} type="button" onClick={()=>void run(async()=>{const page=await productionHistory.read(history.next_offset!,applied.query,applied.state);setHistory(old=>old?{receipts:[...old.receipts,...page.receipts],additions:[...old.additions,...page.additions],next_offset:page.next_offset,square_writes_enabled:page.square_writes_enabled}:page)})}>Load older inspections</button>}
    </div>}
  </section>
}
