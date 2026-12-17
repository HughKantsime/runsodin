import { outputLabel } from './orderValues'
import { useTranslation } from '../../contexts/I18nContext'
import {InspectionFields, inspectionDetails} from './InspectionDetails'
import OutsidePrintBinding from './OutsidePrintBinding'
import ProductionHistory from './ProductionHistory'
import { useEffect, useRef, useState } from 'react'
import { production, ProductionState, ProductionJob, OutsideProductionJob, RecipeOutput } from '../../api/production'
import { square } from '../../api/square'
import { getCurrentUser } from '../../permissions'

export default function ProductionBatches({products,inspectJobId}:{products:{id:number;name:string}[];inspectJobId?:number}) {
  const { t } = useTranslation()
  const [open,setOpen]=useState(false),[busy,setBusy]=useState(false),[error,setError]=useState('')
  const [state,setState]=useState<ProductionState|null>(null),[jobs,setJobs]=useState<(ProductionJob|OutsideProductionJob)[]>([])
  const [jobOffset,setJobOffset]=useState<number|null>(null)
  const [showRecipeEditor,setShowRecipeEditor]=useState(false)
  const [name,setName]=useState(''),[materials,setMaterials]=useState(''),[reference,setReference]=useState('')
  const [qualified,setQualified]=useState(false),[outputs,setOutputs]=useState<RecipeOutput[]>([{product_id:0,kind:'main',expected:1}])
  const [recipeId,setRecipeId]=useState(''),[job,setJob]=useState(''),[confirmed,setConfirmed]=useState(false)
  const [counts,setCounts]=useState<{accepted:string;rejected:string;baseline_disposition?:'in_baseline'|'send'}[]>([]),[notice,setNotice]=useState('')
  const [inspectionVersion,setInspectionVersion]=useState(0)
  const [historyRevision,setHistoryRevision]=useState(0)
  const generation=useRef(0)
  const role=getCurrentUser()?.role,admin=role==='admin',operator=role==='admin'||role==='operator',recipe=state?.recipes.find(r=>r.id===recipeId)
  const run=async(fn:()=>Promise<void>)=>{setBusy(true);setError('');try{await fn()}catch(e){setError(e instanceof Error?e.message:t('batch.could_not_complete_the_request'))}finally{setBusy(false)}}
  const load=async()=>{
    const g=++generation.current
    const [s,j]=await Promise.all([production.state(),operator?production.jobs(0,inspectJobId):Promise.resolve({jobs:[],next_offset:null})])
    if(inspectJobId){
      while(s.next_offset!==null){const page=await production.state(s.next_offset);s.recipes.push(...page.recipes);s.next_offset=page.next_offset}
    }
    if(g===generation.current){
      if(inspectJobId){
        const target=j.jobs.find(v=>!v.kind&&v.id===inspectJobId)
        if(!target)throw new Error(t('batch.inspection_unavailable_for_this_job'))
        setJob(String(inspectJobId))
        const matches=s.recipes.filter(r=>r.qualified&&r.payload&&Object.keys(r.payload).every(k=>r.payload![k]===(target.payload as Record<string,unknown>)[k]))
        if(matches.length===1){setRecipeId(matches[0].id);setCounts(matches[0].outputs.map(()=>({accepted:'',rejected:''})))}
        else setError(matches.length?t('batch.recipe_ambiguous_review_the_recipe'):t('batch.no_qualified_recipe_for_this'))
      }
      setState(s);setJobs(j.jobs);setJobOffset(j.next_offset);setHistoryRevision(old=>old+1)}
  }
  useEffect(()=>{if(inspectJobId){setOpen(true);void run(load)}},[inspectJobId])
  const toggle=()=>{const next=!open;setOpen(next);if(next)void run(load)}
  const selectRecipe=(id:string)=>{setRecipeId(id);setConfirmed(false);setNotice('');setCounts((state?.recipes.find(r=>r.id===id)?.outputs??[]).map(()=>({accepted:'',rejected:''})))}
  const readyCounts=!!recipe&&counts.length===recipe.outputs.length&&counts.every((c,i)=>c.accepted!==''&&c.rejected!==''&&Number.isInteger(Number(c.accepted))&&Number.isInteger(Number(c.rejected))&&Number(c.accepted)>=0&&Number(c.rejected)>=0&&Number(c.accepted)+Number(c.rejected)===recipe.outputs[i].expected)
  const input='w-full min-w-0 rounded-md px-3 py-2 bg-[var(--brand-content-bg)] border border-[var(--brand-card-border)]'
  const button='px-3 py-2 rounded-md border border-[var(--brand-card-border)] disabled:opacity-50 text-sm'
  return <section className="mb-6 rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-card-bg)] p-4">
    <button type="button" aria-expanded={open} className="font-medium text-[var(--brand-primary)]" disabled={busy} onClick={toggle}>{t('batch.recipes_and_finished_batches')}</button>
    {open&&<div className="mt-3 space-y-4" aria-busy={busy}>
      <p className="text-sm text-[var(--brand-muted)]">{t('batch.a_completed_print_still_needs')}</p>
      {busy&&<p role="status">{t('piece.working')}</p>}{error&&<p role="alert" className="text-red-400 break-words">{error}</p>}{notice&&<p role="status">{notice}</p>}
      <button className={button} disabled={busy} onClick={()=>void run(load)}>{t('batch.reload_batches')}</button>
      {operator&&<div className="space-y-2"><p className="text-sm">{t('batch.only_completed_single_attempt_jobs')}</p>
        {jobs.length===0&&<p>{t('batch.no_eligible_completed_print_jobs')}</p>}
        {jobOffset!==null&&<button className={button} disabled={busy} onClick={()=>void run(async()=>{const page=await production.jobs(jobOffset);setJobs(old=>[...old,...page.jobs]);setJobOffset(page.next_offset)})}>{t('batch.load_older_completed_jobs')}</button>}
      </div>}
      {operator&&state&&<OutsidePrintBinding recipes={state.recipes} products={products} admin={admin} onBound={load}/>}
      {admin&&<button className={button} disabled={busy} type="button" aria-expanded={showRecipeEditor} onClick={()=>setShowRecipeEditor(old=>!old)}>{t('batch.create_recipe_revision')}</button>}
      {admin&&showRecipeEditor&&<form className="space-y-3 border-t border-[var(--brand-card-border)] pt-3" onSubmit={e=>{e.preventDefault();void run(async()=>{
        const saved=await production.recipe({reference_job_id:Number(reference),name,materials,qualification_confirmed:qualified,outputs})
        await load();setNotice(t('batch.saved_changing_it_requires_a', { value: saved.qualified?t('batch.qualified_recipe'):t('batch.draft_recipe') }));setQualified(false)
      })}}>
        <h3 className="font-medium">{t('batch.create_a_recipe_revision')}</h3>
        <label className="block text-sm">{t('batch.recipe_name')}<input className={input} value={name} maxLength={160} disabled={busy} onChange={e=>setName(e.target.value)} required/></label>
        <label className="block text-sm">{t('batch.successful_reference_job')}<select aria-label={t('batch.successful_reference_job')} className={input} value={reference} disabled={busy} onChange={e=>{setReference(e.target.value);setQualified(false)}} required><option value="">{t('batch.choose_completed_job')}</option>{jobs.filter((v):v is ProductionJob=>!v.kind).map(j=><option value={j.id} key={j.id}>{t('batch.job_plate', { name: j.name, id: j.id, detail: j.payload.plate_index+1 })}</option>)}</select></label>
        <label className="block text-sm">{t('batch.material_and_color_requirements')}<textarea className={input} value={materials} maxLength={1000} disabled={busy} onChange={e=>{setQualified(false);setMaterials(e.target.value)}} placeholder={t('batch.material_colors_or_allowed_alternatives')} required/></label>
        <p className="text-sm">{t('batch.fixed_output_per_plate_including')}</p>
        {outputs.map((o,i)=><fieldset className="space-y-2 rounded-md border border-[var(--brand-card-border)] p-3" key={i}><legend>{t('batch.output', { value: i+1 })}</legend>
          <label className="block text-sm">{t('labels.product')}<select aria-label={t('batch.output_product', { value: i+1 })} className={input} value={o.product_id||''} disabled={busy} required onChange={e=>{setQualified(false);setOutputs(old=>old.map((v,n)=>n===i?{...v,product_id:Number(e.target.value)}:v))}}><option value="">{t('missed.choose_product')}</option>{products.map(p=><option value={p.id} key={p.id}>{p.name}</option>)}</select></label>
          <label className="block text-sm">{t('outside.output_type')}<select aria-label={t('batch.output_type', { value: i+1 })} className={input} value={o.kind} disabled={busy} onChange={e=>{setQualified(false);setOutputs(old=>old.map((v,n)=>n===i?{...v,kind:e.target.value as 'main'|'flush'}:v))}}><option value="main">{t('outside.main_product')}</option><option value="flush">{t('outside.sellable_flush_product')}</option></select></label>
          <label className="block text-sm">{t('missed.expected_pieces')}<input aria-label={t('batch.output_expected_pieces', { value: i+1 })} type="number" min="1" max="10000" step="1" required className={input} disabled={busy} value={o.expected} onChange={e=>{setQualified(false);setOutputs(old=>old.map((v,n)=>n===i?{...v,expected:Number(e.target.value)}:v))}}/></label>
          {outputs.length>1&&<button type="button" className={button} disabled={busy} onClick={()=>{setQualified(false);setOutputs(old=>old.filter((_,n)=>n!==i))}}>{t('batch.remove_output', { value: i+1 })}</button>}
        </fieldset>)}
        <button type="button" className={button} disabled={busy||outputs.length>=8} onClick={()=>{setQualified(false);setOutputs(old=>[...old,{product_id:0,kind:'flush',expected:1}])}}>{t('batch.add_output')}</button>
        <label className="flex items-start gap-2 text-sm"><input type="checkbox" checked={qualified} disabled={busy} onChange={e=>setQualified(e.target.checked)}/>{t('batch.i_verified_this_reference_print')}</label>
        <button className={button} type="submit" disabled={busy||!reference||!name.trim()||!materials.trim()||outputs.some(o=>!o.product_id||!Number.isInteger(o.expected)||o.expected<1)}>{t('batch.save_recipe_revision')}</button>
      </form>}
      {state&&<div className="space-y-2"><h3 className="font-medium">{t('batch.recipe_revisions')}</h3>{state.recipes.length===0&&<p>{t('batch.no_recipes_yet')}</p>}{state.recipes.map(r=><div key={r.id} className="text-sm break-words">{r.name} · {r.qualified?t('batch.qualified'):t('batch.draft')} · {r.outputs.map(o=>`${o.expected} ${o.product_name} (${outputLabel(o.kind,t)})`).join(', ')}<p className="text-[var(--brand-muted)]">{r.materials}</p>{r.qualified_from_outside_print&&<p>{t('batch.qualified_from_owner_attested_outside', { print_job_id: r.outside_print_evidence?.print_job_id })}</p>}{admin&&<button className={button} disabled={busy} type="button" onClick={()=>{setName(r.name);setMaterials(r.materials);setReference(r.reference_job_id===null?'':String(r.reference_job_id));setOutputs(r.outputs.map(o=>({product_id:o.product_id,kind:o.kind,expected:o.expected})));setQualified(false);setShowRecipeEditor(true)}}>{t('batch.use_as_new_revision')}</button>}</div>)}
        {state.next_offset!==null&&<button className={button} disabled={busy} onClick={()=>void run(async()=>{const page=await production.state(state.next_offset!);setState(old=>old?{...old,recipes:[...old.recipes,...page.recipes],next_offset:page.next_offset}:page)})}>{t('batch.load_more_recipes')}</button>}
      </div>}
      {operator&&<form className="space-y-3 border-t border-[var(--brand-card-border)] pt-3" onSubmit={e=>{e.preventDefault();if(!recipe)return;const details=inspectionDetails(e.currentTarget);void run(async()=>{
        const revision=counts.some(c=>Number(c.accepted)>0)?(await square.status()).revision:null
        const saved=await production.inspect({...details,recipe_id:recipe.id,...(job.startsWith('outside:')?{print_job_id:Number(job.slice(8))}:{job_id:Number(job)}),square_revision:revision,inspection_confirmed:confirmed,
          outputs:recipe.outputs.map((o,i)=>({product_id:o.product_id,kind:o.kind,accepted:Number(counts[i].accepted),rejected:Number(counts[i].rejected),...(counts[i].baseline_disposition?{baseline_disposition:counts[i].baseline_disposition}:{})}))})
        setInspectionVersion(v=>v+1);await load();setConfirmed(false);setNotice(t('batch.inspection_recorded_for', { value: saved.print_job_id?t('batch.outside_print', { print_job_id: saved.print_job_id }):t('addition.job',{id:saved.job_id}), other: saved.stock_status==='prepared'?t('batch.square_addition_prepared_not_sent'):saved.stock_status==='in_baseline'?t('batch.accepted_output_counted_in_baseline'):t('batch.no_sellable_pieces_added') }))
      })}}>
        <h3 className="font-medium">{t('batch.inspect_a_finished_batch')}</h3>
        <label className="block text-sm">{t('batch.qualified_recipe')}<select aria-label={t('batch.qualified_recipe')} className={input} value={recipeId} disabled={busy} required onChange={e=>selectRecipe(e.target.value)}><option value="">{t('outside.choose_recipe')}</option>{state?.recipes.filter(r=>r.qualified).map(r=><option key={r.id} value={r.id}>{r.name} · {r.id.slice(0,8)}</option>)}</select></label>
        <label className="block text-sm">{t('batch.completed_batch_job')}<select aria-label={t('batch.completed_batch_job')} className={input} value={job} disabled={busy} required onChange={e=>{setJob(e.target.value);setConfirmed(false)}}><option value="">{t('batch.choose_completed_job')}</option>{jobs.map(j=>'print_job_id' in j?<option key={`outside:${j.print_job_id}`} value={`outside:${j.print_job_id}`}>{t('batch.owner_attested_outside_print', { name: j.name, print_job_id: j.print_job_id })}</option>:<option key={j.id} value={j.id}>{t('finishing.job', { name: j.name, id: j.id })}</option>)}</select></label>
        {recipe && recipe.outputs.every(o=>o.kind==='main') && <p>{t('batch.this_recipe_counts_main_pieces')}</p>}
        {recipe?.outputs.map((o,i)=><fieldset key={`${o.product_id}-${o.kind}`} className="space-y-2 rounded-md border border-[var(--brand-card-border)] p-3"><legend className="text-sm">{t('batch.expected', { product_name: o.product_name, kind: outputLabel(o.kind,t), expected: o.expected })}</legend>
          {(['accepted','rejected'] as const).map(kind=><label key={kind} className="block text-sm">{kind==='accepted'?t('batch.sellable_pieces'):t('missed.rejected_pieces')}<input aria-label={`${o.product_name} ${outputLabel(o.kind,t)} ${t.locale==='en'?kind:kind==='accepted'?t('batch.sellable_pieces'):t('missed.rejected_pieces')}`} className={input} type="number" min="0" max={o.expected} step="1" required disabled={busy} value={counts[i]?.[kind]??''} onChange={e=>{setConfirmed(false);setCounts(old=>old.map((v,n)=>n===i?{...v,[kind]:e.target.value}:v))}}/></label>)}
          <label className="block text-sm">{t('batch.baseline_membership_required_for_older')}<select aria-label={t('batch.baseline_membership', { product_name: o.product_name, kind: outputLabel(o.kind,t) })} className={input} disabled={busy} value={counts[i]?.baseline_disposition??''} onChange={e=>{setConfirmed(false);setCounts(old=>old.map((v,n)=>n===i?{...v,baseline_disposition:(e.target.value||undefined) as 'in_baseline'|'send'|undefined}:v))}}><option value="">{t('batch.choose_if_required')}</option><option value="in_baseline">{t('missed.counted_in_baseline')}</option><option value="send">{t('missed.not_counted_send')}</option></select></label>
        </fieldset>)}
        <InspectionFields disabled={busy} key={inspectionVersion}/>
        <label className="flex items-start gap-2 text-sm"><input type="checkbox" checked={confirmed} disabled={busy} onChange={e=>setConfirmed(e.target.checked)}/>{t('batch.i_inspected_this_physical_batch')}</label>
        <button className={button} type="submit" disabled={busy||!recipe?.qualified||!job||!confirmed||!readyCounts}>{t('batch.record_inspection')}</button>
      </form>}
      <ProductionHistory operator={operator} admin={admin} products={products} refreshKey={historyRevision}/>
    </div>}
  </section>
}
