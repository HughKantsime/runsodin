import { useTranslation } from '../../contexts/I18nContext'
import { useEffect, useState, type FormEvent } from 'react'
import { production, type Inspection, type Recipe, type RecipeOutput } from '../../api/production'
import { square } from '../../api/square'
import { InspectionFields, inspectionDetails } from './InspectionDetails'

const input = 'block w-full rounded border border-[var(--brand-card-border)] bg-[var(--brand-content-bg)] p-2'
const button = 'rounded border border-[var(--brand-card-border)] px-3 py-2 disabled:opacity-50'
type Props = {
  receipt: Inspection; products: {id:number; name:string}[]; admin: boolean
  close: () => void; saved: () => void
}

export default function MissedPieces({receipt, products, admin, close, saved}: Props) {
  const { t } = useTranslation()
  const [recipes, setRecipes] = useState<Recipe[]>([])
  const [selected, setSelected] = useState('')
  const [confirmed, setConfirmed] = useState(false)
  const [extra, setExtra] = useState<RecipeOutput[]>([{product_id:0, kind:'flush', expected:1}])
  const [busy, setBusy] = useState(true), [error, setError] = useState('')
  useEffect(() => {
    let active = true
    async function load() {
      const all: Recipe[] = []
      let offset: number | null = 0
      do {
        const page = await production.state(offset)
        all.push(...page.recipes)
        offset = page.next_offset
      } while (offset !== null)
      if (active) {
        setRecipes(all)
        const matches = all.filter(r => r.qualified && r.extends_recipe_id === receipt.recipe_id)
        setSelected(matches.length === 1 ? matches[0].id : '')
      }
    }
    load().catch(e => {if (active) setError(e.message)}).finally(() => {if (active) setBusy(false)})
    return () => {active = false}
  }, [receipt.recipe_id])

  const base = recipes.find(r => r.id === receipt.recipe_id)
  const revisions = recipes.filter(r => r.qualified && r.extends_recipe_id === receipt.recipe_id)
  const revision = revisions.find(r => r.id === selected)
  const outputs = revision?.outputs.filter(o => !receipt.outputs.some(first => first.product_id === o.product_id && first.kind === o.kind)) ?? []
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const fields = new FormData(event.currentTarget), details = inspectionDetails(event.currentTarget)
    if (!confirmed) return
    setBusy(true)
    setError('')
    try {
      if (!revision && base?.reference_job_id && admin) {
        const original = base.outputs.map(({product_id,kind,expected}) => ({product_id,kind,expected}))
        const result = await production.recipe({extends_recipe_id:base.id, reference_job_id:base.reference_job_id,
          name:base.name, materials:base.materials, qualification_confirmed:true, outputs:[...original,...extra]})
        setRecipes(old => [...old,result])
        setConfirmed(false)
        setSelected(result.id)
      } else if (revision) {
        const counts = outputs.map((o,i) => {
          const choice = fields.get('baseline'+i)
          const baseline_disposition: 'send'|'in_baseline'|undefined = choice === 'send' || choice === 'in_baseline' ? choice : undefined
          return {product_id:o.product_id, kind:o.kind, accepted:Number(fields.get('accepted'+i)),
            rejected:Number(fields.get('rejected'+i)), baseline_disposition}
        })
        if (counts.some((o,i) => o.accepted + o.rejected !== outputs[i].expected)) {
          throw new Error(t('missed.the_accepted_and_rejected_pieces'))
        }
        const squareRevision = counts.some(o => o.accepted > 0) ? (await square.status()).revision : null
        await production.inspect({...details, recipe_id:revision.id, job_id:receipt.job_id, supplement_of:receipt.id,
          inspection_confirmed:true, not_already_added_confirmed:true, square_revision:squareRevision, outputs:counts})
        saved()
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : t('missed.could_not_save_these_pieces'))
    } finally { setBusy(false) }
  }
  return <div className="space-y-2">
    <h4>{t('missed.add_pieces_missed_at_inspection')}</h4>
    <p>{t('missed.the_original_count_above_stays')}</p>
    {error && <p role="alert">{error}</p>}
    {busy && <p role="status">{t('piece.working')}</p>}
    <label className="block">{t('missed.extended_recipe')}<select className={input} disabled={busy} value={selected} onChange={e=>{setSelected(e.target.value);setConfirmed(false)}}>
      <option value="">{admin?t('missed.create_a_revision'):t('missed.choose_a_revision')}</option>
      {revisions.map(r=><option key={r.id} value={r.id}>{r.name} · {r.id.slice(0,8)}</option>)}
    </select></label>
    <form key={selected} onSubmit={submit} onChange={event=>{
      if (!(event.target instanceof HTMLInputElement && event.target.type === 'checkbox')) setConfirmed(false)
    }}><fieldset className="space-y-2" disabled={busy}>
      {revision ? <>
        {outputs.map((o,i)=><fieldset key={o.product_id} className="space-y-2"><legend>{t('missed.flush', { product_name: o.product_name, count: o.expected })}</legend>
          <label>{t('missed.accepted_pieces')}<input className={input} type="number" name={'accepted'+i} min={0} max={o.expected} required/></label>
          <label>{t('missed.rejected_pieces')}<input className={input} type="number" name={'rejected'+i} min={0} max={o.expected} required/></label>
          <label>{t('missed.baseline_count')}<select className={input} name={'baseline'+i}><option value="">{t('missed.choose_if_needed')}</option>
            <option value="in_baseline">{t('missed.counted_in_baseline')}</option><option value="send">{t('missed.not_counted_send')}</option></select></label>
        </fieldset>)}
        <InspectionFields disabled={busy}/>
        <label className="block"><input type="checkbox" checked={confirmed} onChange={e=>setConfirmed(e.target.checked)} required/> {t('missed.i_inspected_these_pieces_and')}</label>
        <button className={button} disabled={!confirmed}>{t('missed.record_additional_pieces')}</button>
      </> : admin && base?.reference_job_id ? <>
        <p>{t('missed.reference_job', { reference_job_id: base.reference_job_id, materials: base.materials })}</p>
        {extra.map((o,i)=><fieldset key={i}><legend>{t('missed.added_flush_output', { value: i+1 })}</legend>
          <label>{t('labels.product')}<select className={input} required value={o.product_id||''} onChange={e=>setExtra(old=>old.map((v,n)=>n===i?{...v,product_id:Number(e.target.value)}:v))}>
            <option value="">{t('missed.choose_product')}</option>{products.map(p=><option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
          <label>{t('missed.expected_pieces')}<input className={input} required type="number" min={1} max={10000} value={o.expected||''} onChange={e=>setExtra(old=>old.map((v,n)=>n===i?{...v,expected:Number(e.target.value)}:v))}/></label>
          {extra.length>1 && <button className={button} type="button" onClick={()=>{setExtra(old=>old.filter((_,n)=>n!==i));setConfirmed(false)}}>{t('missed.remove_output')}</button>}
        </fieldset>)}
        {base.outputs.length+extra.length<8 && <button className={button} type="button" onClick={()=>{setExtra(old=>[...old,{product_id:0,kind:'flush',expected:1}]);setConfirmed(false)}}>{t('missed.add_another_flush_output')}</button>}
        <label className="block"><input type="checkbox" checked={confirmed} onChange={e=>setConfirmed(e.target.checked)} required/> {t('missed.i_verified_the_added_pieces')}</label>
        <button className={button} disabled={!confirmed}>{t('missed.save_extended_recipe')}</button>
      </> : !busy && <p>{t('missed.choose_a_qualified_revision_that')}</p>}
    </fieldset></form>
    <button type="button" disabled={busy} className={button} onClick={close}>{t('common.close')}</button>
  </div>
}
