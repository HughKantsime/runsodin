import { useTranslation } from '../../contexts/I18nContext'
import { displayName } from '../../utils/displayName'
import { useState } from 'react'
import { printJobs } from '../../api/jobs'
import type { PrintJob } from '../../types'
import { production, Recipe, RecipeOutput } from '../../api/production'

export default function OutsidePrintBinding({recipes,products,admin,onBound}:{
  recipes:Recipe[];products:{id:number;name:string}[];admin:boolean;onBound:()=>Promise<void>
}) {
  const { t } = useTranslation()
  const [open,setOpen]=useState(false),[qualify,setQualify]=useState(false),[busy,setBusy]=useState(false)
  const [printId,setPrintId]=useState(''),[recipeId,setRecipeId]=useState(''),[printerId,setPrinterId]=useState('')
  const [fileId,setFileId]=useState(''),[plate,setPlate]=useState('1'),[name,setName]=useState(''),[materials,setMaterials]=useState('')
  const [outside,setOutside]=useState(false),[fileConfirmed,setFileConfirmed]=useState(false),[yieldConfirmed,setYieldConfirmed]=useState(false)
  const [outputs,setOutputs]=useState<RecipeOutput[]>([{product_id:0,kind:'main',expected:1}])
  const [recent,setRecent]=useState<PrintJob[]|null>(null)
  const [error,setError]=useState(''),[notice,setNotice]=useState('')
  const input='block w-full rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-content-bg)] px-3 py-2'
  const button='rounded-md border border-[var(--brand-card-border)] px-3 py-2 disabled:opacity-50'
  const valid=outside&&fileConfirmed&&Number(printId)>0&&(qualify?
    Number(printerId)>0&&Number(plate)>0&&name.trim()&&materials.trim()&&yieldConfirmed&&outputs.every(o=>o.product_id>0&&Number.isInteger(o.expected)&&o.expected>0):!!recipeId)
  const resetConfirmations=()=>{setOutside(false);setFileConfirmed(false);setYieldConfirmed(false);setNotice('')}
  return <div>
    <button type="button" className={button} aria-expanded={open} disabled={busy} onClick={()=>setOpen(!open)}>{t('outside.bind_an_outside_print')}</button>
    {open&&<form className="mt-3 space-y-3" aria-busy={busy} onSubmit={async e=>{
      e.preventDefault();if(!valid||busy)return
      setBusy(true);setError('');setNotice('')
      try {
        const attestation={started_outside_odin:true as const,file_revision_confirmed:true as const}
        const saved=qualify?await production.qualifyOutside(Number(printId),{
          printer_id:Number(printerId),...(fileId?{print_file_id:Number(fileId)}:{}),plate_index:Number(plate)-1,
          name,materials,qualification_confirmed:true,outputs,attestation,
        }):await production.bindOutside(Number(printId),{recipe_id:recipeId,attestation})
        resetConfirmations()
        setNotice(qualify ? t('outside.bound_qualified', { print_job_id: saved.print_job_id })
          : t('outside.outside_print_bound_inspect_the', { print_job_id: saved.print_job_id }))
        await onBound()
      }catch(e){setError(e instanceof Error?e.message:t('outside.could_not_bind_this_print'))}
      finally{setBusy(false)}
    }}>
      <p>{t('outside.choose_the_completed_observed_print')}</p>
      <button type="button" className={button} disabled={busy} onClick={async()=>{setBusy(true);setError('');try{setRecent(await printJobs.list({status:'completed',limit:100}))}catch(e){setError(e instanceof Error?e.message:t('outside.could_not_load_observed_prints'))}finally{setBusy(false)}}}>{t('outside.load_recent_completed_prints')}</button>
      {recent&&<label>{t('outside.recent_completed_print')}<select className={input} disabled={busy} value={recent.some(p=>String(p.id)===printId)?printId:''} onChange={e=>{const selected=recent.find(p=>String(p.id)===e.target.value);if(selected){setPrintId(String(selected.id));setPrinterId(String(selected.printer_id));resetConfirmations()}}}><option value="">{t('outside.choose_observed_print')}</option>{recent.map(p=><option value={p.id} key={p.id}>{t('outside.print', { value: displayName(p,t('common.unnamed_print')), id: p.id, detail: String(p.printer_name||t('jobs.printer_number', { id: p.printer_id })) })}</option>)}</select></label>}
      {recent?.length===0&&<p>{t('outside.no_recent_completed_prints_found')}</p>}
      {error&&<p role="alert">{error}</p>}{notice&&<p role="status">{notice}</p>}
      <label>{t('outside.outside_print_id')}<input className={input} type="number" min="1" step="1" required disabled={busy} value={printId} onChange={e=>{setPrintId(e.target.value);resetConfirmations()}}/></label>
      {admin&&<label className="block"><input type="checkbox" disabled={busy} checked={qualify} onChange={e=>{setQualify(e.target.checked);resetConfirmations()}}/>{t('outside.qualify_a_new_recipe_from')}</label>}
      {!qualify?<label>{t('outside.existing_qualified_recipe')}<select className={input} required disabled={busy} value={recipeId} onChange={e=>{setRecipeId(e.target.value);resetConfirmations()}}><option value="">{t('outside.choose_recipe')}</option>{recipes.filter(r=>r.qualified).map(r=><option key={r.id} value={r.id}>{r.name}</option>)}</select></label>:<fieldset disabled={busy} className="space-y-3">
        <legend>{t('outside.new_recipe_from_an_owner')}</legend>
        <label>{t('outside.observed_printer_id')}<input className={input} type="number" min="1" step="1" required value={printerId} onChange={e=>{setPrinterId(e.target.value);resetConfirmations()}}/></label>
        <label>{t('outside.print_file_id_optional_for')}<input className={input} type="number" min="1" step="1" value={fileId} onChange={e=>{setFileId(e.target.value);resetConfirmations()}}/></label>
        <p>{t('outside.if_the_observed_filename_matches')}</p>
        <label>{t('outside.printed_plate_number')}<input className={input} type="number" min="1" step="1" required value={plate} onChange={e=>{setPlate(e.target.value);resetConfirmations()}}/></label>
        <label>{t('outside.outside_recipe_name')}<input className={input} required maxLength={160} value={name} onChange={e=>{setName(e.target.value);setYieldConfirmed(false)}}/></label>
        <label>{t('outside.outside_recipe_material_and_colors')}<textarea className={input} required maxLength={1000} value={materials} onChange={e=>{setMaterials(e.target.value);setYieldConfirmed(false)}}/></label>
        {outputs.map((o,i)=><fieldset key={i} className="space-y-2"><legend>{t('outside.outside_output', { value: i+1 })}</legend>
          <label>{t('labels.product')}<select aria-label={t('outside.outside_output_product', { value: i+1 })} className={input} required value={o.product_id||''} onChange={e=>{setYieldConfirmed(false);setOutputs(old=>old.map((v,n)=>n===i?{...v,product_id:Number(e.target.value)}:v))}}><option value="">{t('missed.choose_product')}</option>{products.map(p=><option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
          <label>{t('outside.output_type')}<select aria-label={t('outside.outside_output_type', { value: i+1 })} className={input} value={o.kind} onChange={e=>{setYieldConfirmed(false);setOutputs(old=>old.map((v,n)=>n===i?{...v,kind:e.target.value as 'main'|'flush'}:v))}}><option value="main">{t('outside.main_product')}</option><option value="flush">{t('outside.sellable_flush_product')}</option></select></label>
          <label>{t('missed.expected_pieces')}<input aria-label={t('outside.outside_output_expected_pieces', { value: i+1 })} className={input} type="number" min="1" max="10000" step="1" required value={o.expected} onChange={e=>{setYieldConfirmed(false);setOutputs(old=>old.map((v,n)=>n===i?{...v,expected:Number(e.target.value)}:v))}}/></label>
          {outputs.length>1&&<button type="button" className={button} onClick={()=>{setYieldConfirmed(false);setOutputs(old=>old.filter((_,n)=>i!==n))}}>{t('outside.remove_outside_output', { value: i+1 })}</button>}
        </fieldset>)}
        <button type="button" className={button} disabled={outputs.length>=8} onClick={()=>{setYieldConfirmed(false);setOutputs(old=>[...old,{product_id:0,kind:'flush',expected:1}])}}>{t('outside.add_outside_output')}</button>
        <label className="block"><input type="checkbox" checked={yieldConfirmed} onChange={e=>setYieldConfirmed(e.target.checked)}/>{t('outside.i_verified_the_material_setup')}</label>
      </fieldset>}
      <label className="block"><input type="checkbox" disabled={busy} checked={outside} onChange={e=>setOutside(e.target.checked)}/>{t('outside.i_confirm_this_print_was')}</label>
      <label className="block"><input type="checkbox" disabled={busy} checked={fileConfirmed} onChange={e=>setFileConfirmed(e.target.checked)}/>{t('outside.i_confirm_the_exact_file')}</label>
      <button className={button} type="submit" disabled={busy||!valid}>{qualify?t('outside.qualify_recipe_and_bind_print'):t('outside.bind_completed_outside_print')}</button>
    </form>}
  </div>
}
