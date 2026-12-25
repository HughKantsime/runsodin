import { schedulingNotice } from '../../utils/schedulingNotice'
import { requestMessage } from '../../i18n/requestError'
import { useTranslation } from '../../contexts/I18nContext'
import { RackSlotPreview } from '../shared/AmsMappingEditor'
import { materialLabel } from '../../utils/shared'
import { useRef, useState, type ReactNode } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { dispatchFailure, withColorWarnings } from '../../api/jobDispatch'
import { jobCompletion } from '../../api/jobCompletion'
import { canDo, getCurrentUser } from '../../permissions'
import { isKobraS1 } from '../../utils/printerMapping'

/** The next job for a printer, and the bed-clear confirmation that starts it. */
export default function StartNextPanel({ printerId, active = true, children, visitJobId }: { printerId: number; visitJobId?: number; active?: boolean; children?: ReactNode }) {
  const { t } = useTranslation()
  const client = useQueryClient()
  // An admin session is the owner attesting in the app; anyone else relays the owner's word. The actor is recorded separately.
  const ownerInApp=getCurrentUser()?.role==='admin'
  const [confirmed,setConfirmed]=useState<string|null>(null)
  const [busy,setBusy]=useState(false),[notice,setNotice]=useState(''),[error,setError]=useState('')
  const request=useRef<{id:string;fingerprint:string}|null>(null)
  const {data:next,refetch}=useQuery({queryKey:['next-suggestion',printerId],queryFn:()=>jobCompletion.suggestion(printerId),enabled:active})
  const start=async()=>{
    if(!next?.job_id||!next.fingerprint||confirmed!==next.fingerprint)return
    if(!request.current||request.current.fingerprint!==next.fingerprint)request.current={id:crypto.randomUUID(),fingerprint:next.fingerprint}
    setBusy(true);setError('')
    try{
      const result=await jobCompletion.start(printerId,{suggested_job_id:next.job_id,suggestion_fingerprint:next.fingerprint,request_id:request.current.id,bed_clear_confirmed:true,attestation:ownerInApp?'owner_in_app':'owner_confirmed_to_operator'})
      const labels: Record<string, string> = {
        dispatched: t('start.sent'), admitted: t('start.admitted'), uncertain: t('setupPrinter.unconfirmed'),
        refused: t('start.refused'), preparing: t('setupPrinter.preparing'),
      }
      const status = Object.prototype.hasOwnProperty.call(labels, result.state) ? labels[result.state] : result.state
      if (result.success) {
        const message = withColorWarnings(status, result.color_warnings)
        setNotice(result.availability_notice ? `${message} ${schedulingNotice(result.availability_notice, t)}` : message)
        setConfirmed(null)
      } else {
        setError(result.message ? dispatchFailure(result.message, t) : status || t('start.error'))
        if (result.state === 'refused') request.current = null
      }
      await refetch()
    }catch(e){setError(e instanceof Error ? requestMessage(e, t) || t('start.error') : t('start.error'));setConfirmed(null);await refetch()}
    finally{
      setBusy(false)
      // A refusal can mean the job changed, so the steps on the visit page must reload too.
      if (visitJobId !== undefined) void client.invalidateQueries({ queryKey: ['next-visit'] })
    }
  }
  if (visitJobId !== undefined && next && next.job_id !== visitJobId) {
    return <p role={error ? 'alert' : 'status'}>{error || notice || t('start.changed')}</p>
  }
  const filament = next?.filament === 'no_change' ? t('setupPrinter.no_change')
    : next?.filament === 'change_needed' ? t('setupPrinter.change_needed')
    : next?.filament === 'verify_needed' ? t('setupPrinter.verify_needed') : next?.filament
  const rackPreview = next?.inputs?.rack_preview
  return <>
      {visitJobId === undefined && next&&<p>{next.job_id ? t('start.next', { id: next.job_id, reason: next.reason }) : t('floor.next', { name: next.reason })} · {filament}</p>}
      {next?.availability_notice && <p>{schedulingNotice(next.availability_notice, t)}</p>}
      {rackPreview && <RackSlotPreview preview={rackPreview} />}
      {visitJobId === undefined && next?.load?.map((v,i)=><p key={i}>{t('start.load', { material: materialLabel(v.material), color: v.color, slot: v.slot })}</p>)}
    {children}
      {canDo('jobs.start')&&next?.job_id&&<div className="space-y-2">
        <label className="flex gap-2"><input type="checkbox" checked={!!confirmed&&confirmed===next.fingerprint} disabled={busy} onChange={e=>setConfirmed(e.target.checked?next.fingerprint:null)}/>{ownerInApp?t('start.checked'):t('start.owner')}</label>
        <button type="button" disabled={!confirmed||confirmed!==next.fingerprint||busy||!next.fingerprint} onClick={()=>void start()}>{t('start.confirm')}</button>
      </div>}
      {busy&&<p role="status">{t('start.starting')}</p>}{notice&&<p role="status">{notice}</p>}{error&&<p role="alert">{error}</p>}
  </>
}

const IDLE_STATES = ['STANDBY', 'COMPLETE', 'CANCELLED']

/** Start next is an S1's only way to start, so its first job and one after a manual print start here. */
export function IdleS1StartNext({ printer }: { printer: { id: number; api_type?: string | null; model?: string | null; machine_type?: string | null; gcode_state?: string | null } }) {
  const { t } = useTranslation()
  if (!isKobraS1(printer) || !IDLE_STATES.includes(String(printer.gcode_state || '').toUpperCase())) return null
  return <section aria-label={t('start.title')} className="mb-6 space-y-2 text-sm"><StartNextPanel printerId={printer.id} /></section>
}
