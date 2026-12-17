import { outputLabel } from './orderValues'
import { useTranslation } from '../../contexts/I18nContext'
import {useState} from 'react'
import {assortment,AssortmentState,AssortmentMode,AssortmentPolicy,ReplenishmentPreview} from '../../api/assortment'
import {getCurrentUser} from '../../permissions'
import { parseServerDate } from '../../utils/shared'

type Numbers={reorder_point:string;target:string;minimum_batch:string}
const EMPTY:Numbers={reorder_point:'',target:'',minimum_batch:''}
const drafted=(policy?:AssortmentPolicy|null):Numbers=>policy?{reorder_point:String(policy.reorder_point),target:String(policy.target),minimum_batch:String(policy.minimum_batch)}:EMPTY
const whole=(value:string,least:number)=>/^\d{1,7}$/.test(value)&&Number(value)>=least?Number(value):null

export default function AssortmentPolicyPanel(){
  const { t } = useTranslation()
 const modeLabel=(v:string)=>v==='active'?t('assortment.active'):v==='trial'?t('assortment.trial'):v==='inactive'?t('assortment.inactive'):v
 const [open,setOpen]=useState(false),[busy,setBusy]=useState(false),[error,setError]=useState(''),[notice,setNotice]=useState('')
 const [state,setState]=useState<AssortmentState|null>(null),[productId,setProductId]=useState('')
 const [mode,setMode]=useState<AssortmentMode|''>(''),[draft,setDraft]=useState<Numbers>(EMPTY),[preview,setPreview]=useState<ReplenishmentPreview|null>(null)
 const role=getCurrentUser()?.role,admin=role==='admin',operator=admin||role==='operator'
 const selected=state?.products.find(p=>String(p.id)===productId),saved=drafted(selected?.policy)
 const dirty=mode!==(selected?.policy?.assortment??'')||draft.reorder_point!==saved.reorder_point||draft.target!==saved.target||draft.minimum_batch!==saved.minimum_batch
 const point=whole(draft.reorder_point,0),target=whole(draft.target,0),batch=whole(draft.minimum_batch,1)
 const problem=point===null||target===null||batch===null?t('assortment.enter_whole_numbers_in_all'):target<point?t('assortment.print_up_to_cannot_be'):''
 const number=(field:keyof Numbers,label:string,help:string,least:number)=><label className="block text-sm">{label}<input aria-label={label} className={input} type="number" inputMode="numeric" min={least} step={1} required disabled={busy} value={draft[field]} onChange={e=>{setDraft({...draft,[field]:e.target.value});setPreview(null)}}/><span className="block text-xs opacity-80">{help}</span></label>
 const button='rounded-md border border-[var(--brand-card-border)] px-3 py-2 text-sm disabled:opacity-50'
 const input='w-full min-w-0 rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-content-bg)] px-3 py-2'
 const run=async(fn:()=>Promise<void>)=>{setBusy(true);setError('');setNotice('');try{await fn()}catch(e){setError(e instanceof Error?e.message:t('assortment.could_not_check_assortment'))}finally{setBusy(false)}}
 const load=async()=>{const saved=await assortment.read();setState(saved);const product=saved.products.find(p=>String(p.id)===productId);setMode(product?.policy?.assortment??'');setDraft(drafted(product?.policy));setPreview(null)}
 return <section className="mb-6 rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-card-bg)] p-4">
  <button type="button" className="font-medium text-[var(--brand-primary)]" disabled={busy} aria-expanded={open} onClick={()=>{setOpen(!open);if(!open)void run(load)}}>{t('assortment.show_assortment_and_replenishment')}</button>
  {open&&<div className="mt-3 space-y-3" aria-busy={busy}>
   <p className="text-sm">{t('assortment.help')}</p>
   {busy&&<p role="status">{t('assortment.checking')}</p>}{error&&<p role="alert" className="text-red-400 break-words">{error}</p>}{notice&&<p role="status">{notice}</p>}
   <button type="button" className={button} disabled={busy} onClick={()=>void run(load)}>{t('assortment.reload_assortment')}</button>
   {state?.truncated&&<p>{t('assortment.limit')}</p>}
   <label className="block text-sm">{t('assortment.assortment_product')}<select aria-label={t('assortment.assortment_product')} className={input} disabled={busy} value={productId} onChange={e=>{const p=state?.products.find(p=>String(p.id)===e.target.value);setProductId(e.target.value);setMode(p?.policy?.assortment??'');setDraft(drafted(p?.policy));setPreview(null);setNotice('')}}><option value="">{t('assortment.choose_an_owned_product')}</option>{state?.products.map(p=><option key={p.id} value={p.id}>{p.name} · {p.policy?modeLabel(p.policy.assortment):t('assortment.not_configured')}</option>)}</select></label>
   {selected&&<>
    <p className="text-sm">{selected.policy?t('assortment.summary', { assortment: modeLabel(selected.policy.assortment), reorder_point: selected.policy.reorder_point, target: selected.policy.target, minimum_batch: selected.policy.minimum_batch }):t('assortment.no_routine_stock_policy_assumed')}</p>
    {admin&&<form className="space-y-3" onSubmit={e=>{e.preventDefault();if(!mode||problem||point===null||target===null||batch===null)return;void run(async()=>{const saved=await assortment.save(Number(productId),{revision:state!.revision,assortment:mode,reorder_point:point,target,minimum_batch:batch});setState(saved);setDraft(drafted(saved.products.find(p=>String(p.id)===productId)?.policy));setPreview(null);setNotice(t('assortment.assortment_policy_saved_no_stock'))})}}>
     <label className="block text-sm">{t('assortment.show_assortment_status')}<select aria-label={t('assortment.show_assortment_status')} value={mode} className={input} required disabled={busy} onChange={e=>{setMode(e.target.value as AssortmentMode);setPreview(null)}}><option value="">{t('assortment.choose_status')}</option><option value="active">{t('assortment.active_eligible_for_routine_suggestions')}</option><option value="trial">{t('assortment.trial_deliberate_limited_run')}</option><option value="inactive">{t('assortment.inactive_keep_stock_and_files')}</option></select></label>
     {number('reorder_point',t('assortment.print_more_when_stock_falls'),t('assortment.the_reorder_point_a_count'),0)}
     {number('target',t('assortment.print_up_to'),t('assortment.the_stock_level_to_refill'),0)}
     {number('minimum_batch',t('assortment.smallest_batch_worth_printing'),t('assortment.the_fewest_main_pieces_a'),1)}
     {(draft.reorder_point||draft.target||draft.minimum_batch)&&problem&&<p role="alert" className="text-sm text-red-400">{problem}</p>}
     <button className={button} type="submit" disabled={busy||!mode||!!problem||!dirty}>{t('assortment.save_assortment_policy')}</button>
    </form>}
    {operator&&<button type="button" className={button} disabled={busy||dirty} onClick={()=>void run(async()=>{setPreview(null);setPreview(await assortment.preview(Number(productId)))})}>{t('assortment.check_replenishment')}</button>}
    {dirty&&<p className="text-sm">{t('assortment.save_or_reload_the_policy')}</p>}
   </>}
   {preview&&<article className="space-y-2 rounded-md border border-[var(--brand-card-border)] p-3 text-sm break-words">
    <p role="status">{preview.message}</p>
    {preview.stock&&<p>{t('assortment.square_recorded_quantity_this_is', { value: preview.stock.quantity??t('common.unknown') })}</p>}
    {preview.retrieved_at&&<p>{t('assortment.checked_counts_and_queued_work', { value: parseServerDate(preview.retrieved_at).toLocaleString() })}</p>}
    {preview.recipes.map(r=><div key={r.id} className="space-y-1 border-t border-[var(--brand-card-border)] pt-2"><h3 className="font-medium">{t('assortment.yield', { name: r.name, count: r.main_yield })}</h3><p>{t('assortment.printer', { printer_id: r.printer_id, materials: r.materials })}</p>{r.outputs.map((o,i)=><p key={i}>{o.expected} {o.product_name} ({outputLabel(o.kind,t)})</p>)}</div>)}
    {preview.recipes.length>0&&<p>{t('assortment.advisory')}</p>}
   </article>}
  </div>}
 </section>
}
