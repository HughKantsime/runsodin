import { useTranslation } from '../../contexts/I18nContext'
import { dataFolderLockMessage } from '../../api/client'
import { useRef, useState, useEffect } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { printers, type DispatchRecoveryAction, type DispatchRecoveryInspection } from '../../api'
import { canDo } from '../../permissions'
import { Card, Button, Modal } from '../ui'
import { jobStatusLabel } from '../jobs/jobUtils'
import RestartQuestion from './RestartQuestion'

export default function DispatchRecoveryPanel({ printerId, suppressQuiet }: { printerId: number; suppressQuiet?: boolean }) {
  const { t } = useTranslation()
  const checks = [
    ['printer_checked', t('recover.inspected')],
    ['sender_stopped_and_checked', t('recover.stopped')],
    ['transport_and_device_queues_checked', t('recover.queues')],
    ['no_pending_dispatch_can_arrive', t('recover.pending')],
  ] as const
  const states: Record<string, string> = {
    preparing: t('recover.preparing'), adapter_entered: t('recover.begun'),
    accepted: t('recover.accepted'), uncertain: t('recover.uncertain'),
    education_reservation_retained: t('recover.reserved'),
  }
  function stateLabel(value: string, fallback: string) {
    if (Object.prototype.hasOwnProperty.call(states, value)) return states[value]
    return value ? [value, fallback].join(' · ') : fallback
  }
  const reservations: Record<string, string> = {
    reserved: t('setupPrinter.reserved'), awaiting: t('setupPrinter.awaiting'), running: t('setupPrinter.running'),
  }
  const blockers: Record<string, string> = {
    evidence_unavailable: t('recover.prerequisite'),
    evidence_authority_unavailable: t('recover.prerequisite'),
    configuration_changed: t('recover.changed'),
    hold_required: t('recover.must_hold'),
    education_authority_unresolved: t('recover.edu_auth'),
    status_unavailable: t('recover.telemetry'),
    active_observation: t('recover.active'),
    sender_quiescence_unverified: t('recover.sender'),
    authority_unavailable: t('recover.authority'),
  }
  const client = useQueryClient()
  const submitting = useRef(false)
  const refreshButton = useRef<HTMLButtonElement>(null)
  const activePrinter = useRef(printerId)
  activePrinter.current = printerId
  const [confirmation, setConfirmation] = useState<{ action: DispatchRecoveryAction; snapshot: DispatchRecoveryInspection } | null>(null)
  const [attested, setAttested] = useState<Record<string, boolean>>({})
  const [cancelIntent, setCancelIntent] = useState(false)
  const [notice, setNotice] = useState('')
  const query = useQuery({
    queryKey: ['dispatch-recovery', printerId], queryFn: () => printers.dispatchRecovery(printerId),
    enabled: Number.isInteger(printerId) && printerId > 0, retry: false, staleTime: 0,
    refetchOnMount: 'always',
  })
  useEffect(() => { setConfirmation(null); setNotice(''); setAttested({}); setCancelIntent(false) }, [printerId])
  const mutation = useMutation({
    retry: false,
    mutationFn: async ({ action, snapshot, targetId }: { action: DispatchRecoveryAction; snapshot: DispatchRecoveryInspection; targetId: number }) => {
      const body: Record<string, unknown> = { attempt_handle: snapshot.attempt_handle, snapshot_handle: snapshot.snapshot_handle,
        reason_category: action === 'release' ? 'verified_no_pending_dispatch' : 'investigation' }
      if (action === 'reconcile-retain') body.education_action = cancelIntent ? 'request_unbound_cancellation' : 'none'
      if (action === 'release') body.attestation = { version: 1, ...Object.fromEntries(checks.map(([key]) => [key, attested[key] === true])) }
      return printers.recoverDispatch(targetId, action, body)
    },
    onSuccess: async (result, { targetId }) => {
      if (activePrinter.current === targetId) { setNotice(result.outcome === 'released' ? t('recover.released') : result.outcome === 'retained' ? t('recover.retained') : result.outcome === 'held' ? t('recover.held') : result.outcome)
      setConfirmation(null) }
      await Promise.all([['dispatch-recovery', targetId], ['jobs'], ['printers'], ['printer', targetId]].map(queryKey => client.invalidateQueries({ queryKey })))
    },
    onError: async (error, { targetId }) => {
      if (activePrinter.current === targetId) { setNotice(dataFolderLockMessage(error) ?? t('recover.failed'))
      setConfirmation(null) }
      // GET only after every error, including timeout/503/unknown commit. On
      // remount we also GET rather than replaying any prior POST.
      await client.fetchQuery({ queryKey: ['dispatch-recovery', targetId], queryFn: () => printers.dispatchRecovery(targetId), staleTime: 0, retry: false }).catch(() => undefined)
    },
    onSettled: () => { submitting.current = false },
  })
  useEffect(() => {
    if (notice && !mutation.isPending) refreshButton.current?.focus()
  }, [notice, mutation.isPending])
  useEffect(() => {
    if (window.location.hash === '#dispatch-recovery') {
      document.getElementById('dispatch-recovery')?.scrollIntoView?.({ block: 'start' })
    }
  }, [printerId, query.data])
  const data = query.data
  const canWrite = canDo('printers.dispatch_recovery')
  function open(action: DispatchRecoveryAction) {
    if (!data || mutation.isPending) return
    setAttested({}); setCancelIntent(false); setConfirmation({ action, snapshot: data })
  }
  function submit() {
    if (!confirmation || submitting.current) return
    submitting.current = true
    mutation.mutate({ ...confirmation, targetId: printerId })
  }
  // Nothing held for this printer (the usual case): one quiet line that opens on request,
  // not a block of warnings at the top of every printer page.
  const quiet = !data?.restart_question && !notice && !query.isError && !query.isPending && !!data
    && (data.state === 'no_retained_claim' || (data.state === 'investigation_required' && (data.blockers || []).every(code => code === 'evidence_authority_unavailable')))
  if (quiet && suppressQuiet) return null
  if (quiet) return <details className="mb-6 text-sm text-[var(--brand-text-muted)]" data-testid="dispatch-recovery-quiet">
    <summary className="cursor-pointer">{t('recover.quiet')}</summary>
    <p className="mt-2">{data.state === 'no_retained_claim'
      ? t('recover.idle')
      : (data.guidance || t('recover.no_record'))}</p>
    <Button ref={refreshButton} size="sm" variant="ghost" disabled={query.isFetching} onClick={() => query.refetch()}>{t('recover.refresh')}</Button>
  </details>
  return <Card id="dispatch-recovery" className="mb-6 min-w-0 break-words">
    <div className="flex flex-wrap items-center justify-between gap-3 mb-3">
      <h2 className="text-sm font-medium">{t('recover.title')}</h2>
      <Button ref={refreshButton} size="sm" variant="ghost" disabled={query.isFetching || mutation.isPending} onClick={() => query.refetch()}>{t('recover.refresh')}</Button>
    </div>
    {data?.restart_question && <RestartQuestion key={data.restart_question.id} printerId={printerId} question={data.restart_question} onNotice={message => { if (activePrinter.current === printerId) setNotice(message) }} canAnswer={canDo('printers.answer_restart_question') && !!data.answer_restart_question} />}
    {notice && <p role="status" className="mb-3">{notice}</p>}
    {query.isError ? <p role="alert">{t('recover.error')}</p>
      : query.isPending ? <p role="status">{t('recover.loading')}</p>
      : !data ? <p>{t('recover.nothing')}</p>
      : data.state === 'investigation_required' ? <p>{data.guidance || t('recover.ask')}</p>
      : data.state === 'refresh_required' ? <p>{data.guidance || t('recover.wait')}</p> : data.state === 'no_retained_claim' ? <p>{t('recover.no_fence')}</p>
      : <div className="space-y-3 text-sm">
        <p role="status">{t('recover.blocked', { state: stateLabel(data.state, t('recover.investigate')) })}</p>
        <p>{t('recover.job', { printer: printerId, job: data.job_id ?? t('recover.scope') })} {data.job ? <>{t('recover.status', { status: jobStatusLabel(data.job.status, t) })} {data.job.held ? t('recover.on_hold') : t('recover.not_held')}</> : t('recover.unavailable')}</p>
        {data.filament_slots_changed && <p>{t('recover.slots')}</p>}
        <p>{data.receipt_present ? t('recover.receipt') : t('recover.no_receipt')}</p>
        <p>{data.observed_print ? t('recover.observed', { id: data.observed_print.id, status: jobStatusLabel(data.observed_print.status, t) }) : t('recover.no_observation')}</p>
        {data.education && <p>{t('recover.education', { id: data.education.submission_id, status: jobStatusLabel(data.education.status, t),
          reservation: !data.education.reservation_state ? t('recover.none') : Object.prototype.hasOwnProperty.call(reservations, data.education.reservation_state)
            ? reservations[data.education.reservation_state] : data.education.reservation_state })}</p>}
        <p>{t('recover.safety')}</p>
        <p>{t('recover.external')}</p>
        {data.refresh_required&&<p>{data.guidance}</p>}
        {(data.blockers || []).map(code => <p key={code}>{Object.prototype.hasOwnProperty.call(blockers, code) ? blockers[code] : [code, t('recover.prerequisite')].join(' · ')}</p>)}
        {canWrite && data.attempt_handle && <div className="flex flex-wrap gap-2">
          {data.actions?.hold && <Button disabled={mutation.isPending} onClick={() => open('hold')}>{t('recover.hold')}</Button>}
          {data.actions?.reconcile_retain && <Button disabled={mutation.isPending} onClick={() => open('reconcile-retain')}>{t('recover.retain')}</Button>}
          <Button disabled={!data.actions?.release || mutation.isPending} onClick={() => open('release')}>{t('recover.release')}</Button>
        </div>}
      </div>}
    <Modal closeLabel={t('common.close')} isOpen={!!confirmation} onClose={() => { if (!mutation.isPending) setConfirmation(null) }} title={confirmation?.action === 'release' ? t('recover.confirm_title') : t('recover.decision')} size="md">
      {confirmation && <div className="p-4 space-y-4 break-words">
        <p>{t('recover.snapshot', { printer: printerId, job: confirmation.snapshot.job_id, state: stateLabel(confirmation.snapshot.state, t('recover.evidence')) })}</p>
        {confirmation.action === 'release' ? <>
          <p>{t('recover.release_warning')}</p>
          <fieldset className="space-y-3"><legend className="font-medium mb-2">{t('recover.attest')}</legend>
            {checks.map(([key,label]) => <label key={key} className="flex items-start gap-2"><input type="checkbox" checked={!!attested[key]} disabled={mutation.isPending} onChange={e => setAttested({ ...attested, [key]: e.target.checked })} /><span>{label}</span></label>)}
          </fieldset>
        </> : <p>{t('recover.hold_warning')}</p>}
        {confirmation.action === 'reconcile-retain' && confirmation.snapshot.education && ['reserved','awaiting'].includes(confirmation.snapshot.education.reservation_state || '') && <label className="flex gap-2"><input type="checkbox" checked={cancelIntent} onChange={e => setCancelIntent(e.target.checked)} />{t('recover.cancel')}</label>}
        <div data-modal-footer className="flex flex-wrap gap-2">
          <Button disabled={mutation.isPending || (confirmation.action === 'release' && !checks.every(([key]) => attested[key]))} onClick={submit}>{confirmation.action === 'release' ? t('recover.confirm_release') : confirmation.action === 'hold' ? t('recover.confirm_hold') : t('recover.confirm_retain')}</Button>
          <Button variant="ghost" disabled={mutation.isPending} onClick={() => setConfirmation(null)}>{t('common.back')}</Button>
        </div>
      </div>}
    </Modal>
  </Card>
}
