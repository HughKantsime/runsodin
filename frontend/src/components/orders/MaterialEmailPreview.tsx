import { useTranslation } from '../../contexts/I18nContext'
import {useRef,useState} from 'react'
import {previewMaterialEmail,MaterialEmailPreview as Preview} from '../../api/materialPurchases'
export default function MaterialEmailPreview(){
  const { t } = useTranslation()
 const [source,setSource]=useState(''),[result,setResult]=useState<Preview|null>(null),[busy,setBusy]=useState(false),[error,setError]=useState('')
 const generation=useRef(0)
 const clear=()=>{generation.current++;setSource('');setResult(null);setError('')}
 const preview=async()=>{const version=++generation.current;setBusy(true);setError('');setResult(null);try{const value=await previewMaterialEmail(source);if(version===generation.current){setResult(value);setSource('')}}catch{if(version===generation.current)setError(t('purchase.could_not_preview_this_email'))}finally{setBusy(false)}}
 return <details className="space-y-3"><summary>{t('purchase.preview_an_amazon_order_email')}</summary><p>{t('purchase.email_help')}</p>
 <label className="block">{t('purchase.order_email_source')}<textarea className="w-full min-w-0 rounded border border-[var(--brand-card-border)] bg-[var(--brand-content-bg)] p-2" rows={5} maxLength={300000} value={source} disabled={busy} onChange={e=>{generation.current++;setSource(e.target.value);setResult(null);setError('')}}/></label>
 <div className="flex flex-wrap gap-2"><button type="button" disabled={busy||!source} onClick={()=>void preview()} className="rounded border px-3 py-2 disabled:opacity-50">{t('purchase.preview_email_without_importing')}</button><button type="button" onClick={clear} className="rounded border px-3 py-2">{t('purchase.clear_email_preview')}</button></div>
 {busy&&<p role="status">{t('purchase.checking_message_format')}</p>}{error&&<p role="alert">{error}</p>}
 {result&&<div className="space-y-2"><p>{result.message}</p>{result.candidates.map(c=><div key={c.candidate_reference} className="break-words rounded border p-3"><p>{c.title}</p><p>{t('purchase.order_ordered_quantity', { vendor: c.vendor, order_reference: c.order_reference, ordered_quantity: c.ordered_quantity })}</p><p>{c.message}</p></div>)}<p>{t('purchase.no_purchase_lines_or_available')}</p></div>}
 </details>
}
