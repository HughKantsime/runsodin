import { commitmentLabel } from './orderValues'
import { useTranslation } from '../../contexts/I18nContext'
import { formatMoney } from '../../utils/formatMoney'
import ShippingPreparation from './ShippingPreparation'
import {useState} from 'react'
import {showFulfillment,ShowFacts,ShowIntake,ShippingAddress} from '../../api/showFulfillment'

const emptyAddress:ShippingAddress={recipient:'',line1:'',line2:'',city:'',region:'',postal_code:'',country:'US'}
const blank:ShowIntake={revision:null,address:emptyAddress,address_confirmed:false,source:'',dispatch_by:'',dispatch_timezone:'America/New_York',currency:'USD',amount_received_minor:0,payment_method:'square_external',payment_reference:'',payment_received_at:null,payment_confirmed:false}
export function amountToCents(value:string):number|null {
 if(!/^\d{1,7}(\.\d{1,2})?$/.test(value))return null
 const [whole,fraction='']=value.split('.');const result=Number(whole)*100+Number(fraction.padEnd(2,'0'))
 return result<=100000000?result:null
}
function localTime(value:string|null){if(!value)return '';const d=new Date(value);if(!Number.isFinite(d.getTime()))return '';d.setMinutes(d.getMinutes()-d.getTimezoneOffset());return d.toISOString().slice(0,16)}
function iso(value:string){return new Date(value).toISOString()}

export default function ShowFulfillment({orderId,canEdit,canShip,onUpdated}:{orderId:number;canEdit:boolean;canShip:boolean;onUpdated?:(id:number)=>void}){
  const { t } = useTranslation()
  const addressLabels={recipient:t('commitment.recipient'),line1:t('commitment.address_line_1'),line2:t('commitment.address_line_2'),city:t('commitment.city'),region:t('commitment.state'),postal_code:t('commitment.zip_code')}
  const paymentLabel=(v:string)=>t.locale==='en'?v:v==='square_external'?t('commitment.square_receipt_entered_manually'):v==='cash'?t('commitment.cash'):v==='other_external'?t('commitment.other_external_receipt'):v
 const [dirty,setDirty]=useState(false)
 const [open,setOpen]=useState(false),[busy,setBusy]=useState(false),[error,setError]=useState(''),[notice,setNotice]=useState('')
 const [facts,setFacts]=useState<ShowFacts|null>(null),[form,setForm]=useState<ShowIntake>(blank),[amount,setAmount]=useState('0.00'),[paidAt,setPaidAt]=useState('')
 const [carrier,setCarrier]=useState(''),[tracking,setTracking]=useState(''),[handedAt,setHandedAt]=useState(''),[handed,setHanded]=useState(false)
 const button='rounded-md border border-[var(--brand-card-border)] px-3 py-2 text-sm disabled:opacity-50'
 const input='w-full min-w-0 rounded-md border border-[var(--brand-card-border)] bg-[var(--brand-content-bg)] px-3 py-2'
 const run=async(fn:()=>Promise<void>)=>{setBusy(true);setError('');setNotice('');try{await fn()}catch(e){setError(e instanceof Error?e.message:t('commitment.could_not_update_show_order'))}finally{setBusy(false)}}
 const receive=(saved:ShowFacts)=>{setDirty(false);setFacts(saved);const d=saved.details;setForm(d?{...d,revision:saved.revision,address_confirmed:false,payment_confirmed:false}:blank);setAmount(((d?.amount_received_minor??0)/100).toFixed(2));setPaidAt(localTime(d?.payment_received_at??null));setHanded(false)}
 const load=async()=>receive(await showFulfillment.read(orderId))
 const field=(key:keyof ShowIntake,value:unknown)=>{setDirty(true);setForm(old=>({...old,[key]:value,payment_confirmed:false}))}
 const address=(key:keyof ShippingAddress,value:string)=>{setDirty(true);setForm(old=>({...old,address:{...old.address,[key]:value},address_confirmed:false,payment_confirmed:false}))}
 return <section className="space-y-3 border-t border-[var(--brand-card-border)] pt-3">
  <button type="button" className={button} disabled={busy} aria-expanded={open} onClick={()=>{setOpen(!open);if(!open)void run(load)}}>{t('commitment.show_order_shipping_and_payment')}</button>
  {open&&<div className="space-y-3" aria-busy={busy}>
   <p className="text-sm">{t('commitment.payment_notice')}</p>
   {busy&&<p role="status">{t('commitment.saving_or_checking')}</p>}{error&&<p role="alert" className="break-words text-red-400">{error}</p>}{notice&&<p role="status">{notice}</p>}
   <button type="button" className={button} disabled={busy} onClick={()=>void run(load)}>{t('commitment.reload_saved_commitment')}</button>
   {facts&&<div className="space-y-1 text-sm"><p>{t('commitment.status', { value: commitmentLabel(facts.state,t) })}</p><p>{t('commitment.quoted_order_total_including_shipping', { value: facts.quoted_total_minor==null?t('commitment.review_order_quote'):formatMoney(facts.quoted_total_minor / 100, 'USD') })}</p><p>{t('commitment.production', { count: facts.production_remaining })}</p>{facts.details&&<p>{t('commitment.promised_dispatch_by', { dispatch_by: facts.details.dispatch_by, other: facts.overdue?t('commitment.promise_date_has_passed_review'):t('commitment.this_date_is_not_a') })}</p>}{facts.dispatch&&<p>{t('commitment.carrier_handoff', { carrier: facts.dispatch.carrier, tracking_number: facts.dispatch.tracking_number, detail: new Date(facts.dispatch.handed_at).toLocaleString() })}</p>}</div>}
   {!!facts?.payment_history?.length&&<details className="text-sm"><summary>{t('commitment.retained_receipt_history')}</summary>{facts.payment_history.map((h,i)=><p key={i}>{t('commitment.retained', { value: formatMoney(h.amount_received_minor / 100, 'USD'), payment_method: paymentLabel(h.payment_method), payment_reference: h.payment_reference, extra: new Date(h.recorded_at).toLocaleString() })}</p>)}</details>}
   {facts&&facts.quoted_total_minor!=null&&canEdit&&!facts.dispatch&&facts.order_status!=='cancelled'&&facts.order_status!=='shipped'&&<form className="space-y-3" onSubmit={e=>{e.preventDefault();const minor=amountToCents(amount);if(minor==null){setError(t('commitment.enter_a_nonnegative_usd_amount'));return}void run(async()=>{const saved=await showFulfillment.save(orderId,{...form,revision:facts.revision,amount_received_minor:minor,payment_received_at:paidAt===localTime(facts.details?.payment_received_at??null)?(facts.details?.payment_received_at??null):(paidAt?iso(paidAt):null)});receive(saved);setNotice(t('commitment.show_order_facts_saved_no'));onUpdated?.(orderId)})}}>
    <label className="block text-sm">{t('commitment.show_or_source')}<input aria-label={t('commitment.show_or_source')} className={input} maxLength={160} required disabled={busy} value={form.source} onChange={e=>field('source',e.target.value)}/></label>
    <div className="grid gap-3 sm:grid-cols-2">{(['recipient','line1','line2','city','region','postal_code'] as const).map(key=><label className="block text-sm" key={key}>{addressLabels[key]}<input aria-label={t('commitment.shipping', { key: t.locale==='en'?key:addressLabels[key] })} className={input} maxLength={key==='postal_code'?30:key==='recipient'?160:key==='city'||key==='region'?100:200} required={key!=='line2'} disabled={busy} value={form.address[key]} onChange={e=>address(key,e.target.value)}/></label>)}</div>
    <p className="text-sm">{t('commitment.united_states_shipping_only_in')}</p>
    <label className="flex gap-2 text-sm"><input type="checkbox" disabled={busy} checked={form.address_confirmed} onChange={e=>{setDirty(true);setForm(old=>({...old,address_confirmed:e.target.checked}))}}/>{t('commitment.i_confirmed_this_shipping_address')}</label>
    <label className="block text-sm">{t('commitment.promised_dispatch_date')}<input aria-label={t('commitment.promised_dispatch_date')} className={input} type="date" required disabled={busy} value={form.dispatch_by} onChange={e=>field('dispatch_by',e.target.value)}/></label>
    <label className="block text-sm">{t('commitment.promise_time_zone')}<select aria-label={t('commitment.promise_time_zone')} className={input} value={form.dispatch_timezone??'America/New_York'} disabled={busy} onChange={e=>field('dispatch_timezone',e.target.value)}>{['America/New_York','America/Chicago','America/Denver','America/Phoenix','America/Los_Angeles','America/Anchorage','Pacific/Honolulu','UTC'].map(zone=><option key={zone} value={zone}>{zone}</option>)}</select></label>
    <div className="grid gap-3 sm:grid-cols-2"><label className="block text-sm">{t('commitment.amount_already_received_usd')}<input aria-label={t('commitment.amount_received_usd')} inputMode="decimal" className={input} maxLength={12} required disabled={busy} value={amount} onChange={e=>{setAmount(e.target.value);field('payment_confirmed',false)}}/></label>
    <label className="block text-sm">{t('commitment.payment_method')}<select aria-label={t('commitment.payment_method')} className={input} disabled={busy} value={form.payment_method} onChange={e=>field('payment_method',e.target.value)}><option value="square_external">{t('commitment.square_receipt_entered_manually')}</option><option value="cash">{t('commitment.cash')}</option><option value="other_external">{t('commitment.other_external_receipt')}</option></select></label></div>
    <label className="block text-sm">{t('commitment.external_receipt_reference')}<input aria-label={t('commitment.external_receipt_reference')} className={input} maxLength={160} disabled={busy} value={form.payment_reference} onChange={e=>field('payment_reference',e.target.value)}/></label>
    <label className="block text-sm">{t('commitment.actual_payment_time')}<input aria-label={t('commitment.actual_payment_time')} type="datetime-local" className={input} disabled={busy} value={paidAt} onChange={e=>{setPaidAt(e.target.value);field('payment_confirmed',false)}}/></label>
    <label className="flex gap-2 text-sm"><input type="checkbox" disabled={busy} checked={form.payment_confirmed} onChange={e=>{setDirty(true);setForm(old=>({...old,payment_confirmed:e.target.checked}))}}/>{t('commitment.i_checked_the_receipt_and')}</label>
    <label className="block text-sm">{t('commitment.receipt_correction_reason')}<input aria-label={t('commitment.receipt_correction_reason')} className={input} maxLength={400} disabled={busy} value={form.correction_note??''} onChange={e=>field('correction_note',e.target.value)}/></label>
    <p className="text-sm">{t('commitment.after_a_quote_item_or')}</p>
    <button type="submit" className={button} disabled={busy||amountToCents(amount)==null}>{t('commitment.save_show_order_facts')}</button>
   </form>}
   {dirty&&facts?.can_dispatch&&<p>{t('commitment.save_or_reload_edited_details')}</p>}
   {facts?.can_dispatch&&canShip&&!dirty&&<form className="space-y-3 border-t border-[var(--brand-card-border)] pt-3" onSubmit={e=>{e.preventDefault();if(!handed||!facts.revision)return;void run(async()=>{const saved=await showFulfillment.dispatch(orderId,{revision:facts.revision,carrier,tracking_number:tracking,handed_at:iso(handedAt),physically_handed_over:handed});receive(saved);setNotice(t('commitment.physical_parcel_handoff_recorded_no'));onUpdated?.(orderId)})}}>
    <h3 className="font-medium">{t('commitment.confirm_actual_parcel_handoff')}</h3><p className="text-sm">{t('commitment.a_purchased_label_or_tracking')}</p>
    <label className="block text-sm">{t('order.carrier')}<input aria-label={t('commitment.handoff_carrier')} className={input} required maxLength={80} disabled={busy} value={carrier} onChange={e=>{setCarrier(e.target.value);setHanded(false)}}/></label>
    <label className="block text-sm">{t('commitment.tracking')}<input aria-label={t('commitment.handoff_tracking_number')} className={input} required maxLength={100} disabled={busy} value={tracking} onChange={e=>{setTracking(e.target.value);setHanded(false)}}/></label>
    <label className="block text-sm">{t('commitment.actual_handoff_time')}<input aria-label={t('commitment.actual_handoff_time')} type="datetime-local" className={input} required disabled={busy} value={handedAt} onChange={e=>{setHandedAt(e.target.value);setHanded(false)}}/></label>
    <label className="flex gap-2 text-sm"><input type="checkbox" disabled={busy} checked={handed} onChange={e=>setHanded(e.target.checked)}/>{t('commitment.the_completed_parcel_was_physically')}</label>
    <button type="submit" className={button} disabled={busy||!handed||!carrier||!tracking||!handedAt}>{t('commitment.record_physical_handoff')}</button>
   </form>}
   {facts?.details&&facts.revision&&canEdit&&!facts.dispatch&&!dirty&&!['cancelled','shipped'].includes(facts.order_status)&&<ShippingPreparation key={facts.revision} facts={facts} onSaved={saved=>{receive(saved);setNotice(t('commitment.manual_shipping_preparation_saved_no'));onUpdated?.(orderId)}}/>}
   {facts?.state==='cancelled_payment_review'&&<p className="text-sm">{t('commitment.refund')}</p>}
  </div>}
 </section>
}
