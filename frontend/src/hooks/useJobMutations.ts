import { bulkActionLabel } from '../components/jobs/jobUtils'
import { useTranslation } from '../contexts/I18nContext'
import { english } from '../i18n/translate'
import { useState } from 'react'
import { useMutation, useQueryClient, type QueryClient } from '@tanstack/react-query'
import { dispatchFailure, WAKING, withColorWarnings } from '../api/jobDispatch'
import { jobs, approveJob, rejectJob, resubmitJob, bulkOps } from '../api'
import { isH3C } from '../utils/shared'
import toast from 'react-hot-toast'


type PrinterIdentity = Parameters<typeof isH3C>[0]

interface DispatchJob {
  id: number
  printer_id?: number | null
  printer?: PrinterIdentity | null
  ams_preview?: { rack_mapping?: unknown } | null
}

type DispatchTarget = number | DispatchJob

function targetId(target: DispatchTarget) {
  return typeof target === 'number' ? target : target.id
}

function cachedJobs(data: unknown, jobId: number): DispatchJob[] {
  if (!data || typeof data !== 'object') return []
  if (Array.isArray(data)) return data.filter(job => job?.id === jobId)
  if ('pages' in data && Array.isArray(data.pages)) {
    return data.pages.flatMap(page => cachedJobs(page?.items, jobId))
  }
  return 'id' in data && data.id === jobId ? [data as DispatchJob] : []
}

function printerIsRack(printer?: PrinterIdentity | null): boolean | undefined {
  if (printer?.model || printer?.machine_type || (printer?.api_type && printer.api_type !== 'bambu')) {
    return isH3C(printer)
  }
}

function isRackJob(queryClient: QueryClient, target: DispatchTarget): boolean {
  const selected = typeof target === 'number' ? undefined : target
  const selectedRack = printerIsRack(selected?.printer)
  if (selectedRack !== undefined) return selectedRack
  if (selected?.ams_preview?.rack_mapping) return true
  if (selected?.printer_id === null) return false

  const id = targetId(target)
  const rows = [
    ...cachedJobs(queryClient.getQueryData(['job', id]), id),
    ...queryClient.getQueriesData({ queryKey: ['jobs'] }).flatMap(([, data]) => cachedJobs(data, id)),
  ].filter(job => selected?.printer_id == null || job.printer_id === selected.printer_id)
  const assignments = new Set(rows.map(job => job.printer_id).filter(id => id !== undefined))
  if (assignments.size > 1) return false

  const evidence = new Set<boolean | undefined>()
  for (const job of rows) {
    if (job.ams_preview?.rack_mapping) evidence.add(true)
    evidence.add(printerIsRack(job.printer))
  }
  const printerId = selected?.printer_id ?? rows.find(job => job.printer_id != null)?.printer_id
  if (printerId != null) {
    evidence.add(printerIsRack(queryClient.getQueryData<PrinterIdentity>(['printer', String(printerId)])))
    for (const [, data] of queryClient.getQueriesData({ queryKey: ['printers'] })) {
      if (!Array.isArray(data)) continue
      for (const printer of data) {
        if (printer?.id === printerId) evidence.add(printerIsRack(printer))
      }
    }
  }
  return evidence.has(true) && !evidence.has(false)
}

/** A refusal arrives as "some_code: sentence". Show the sentence, and where to fix it when known. */
export function plainRefusal(message: string | null | undefined, options?: { rack?: boolean } | (() => boolean), t = english): string {
  const REFUSAL_NEXT_STEP: Record<string, string> = {
    ams_mapping_required: t('jobAction.slot'),
    printer_maintenance_hold: t('jobAction.release'),
    printer_busy: t('jobAction.wait'),
  }
  const RACK_MAPPING_NEXT_STEP = t('jobAction.position')
  if (!message) return ''
  const match = /^([a-z][a-z0-9_]{2,60}): ([\s\S]+)$/.exec(message.trim())
  if (!match) return dispatchFailure(message.trim(), t)
  if (match[1] === 's1_slot_unusable') return dispatchFailure(match[2].trim(), t)
  let next = REFUSAL_NEXT_STEP[match[1]]
  if (match[1] === 'ams_mapping_required') {
    const detail = match[2]
    // The dispatch gate names H3C positions, ACE slots, or a conventional AMS tray.
    const namesPosition = /\b(?:H3C|position)\b/i.test(detail)
    const namesSlot = /\b(?:ACE slot|No AMS mapping: choose the tray)\b/i.test(detail)
    if (namesPosition || (!namesSlot && (typeof options === 'function' ? options() : options?.rack))) {
      next = RACK_MAPPING_NEXT_STEP
    }
  }
  return next ? `${match[2].trim()} ${next}` : match[2].trim()
}

export function useJobMutations() {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const [dispatchFencedIds, setDispatchFencedIds] = useState<Set<number>>(() => new Set())
  const inv = () => queryClient.invalidateQueries({ queryKey: ['jobs'] })

  const runSchedulerMut = useMutation({
    mutationFn: () => import('../api').then(m => m.scheduler.run()),
    onSuccess: () => { inv(); queryClient.invalidateQueries({ queryKey: ['stats'] }); toast.success(t('jobs.planned')) },
    onError: (err) => toast.error(t('jobAction.scheduler_failed', { value: (err.message || t('common.unknown_error')) })),
  })

  const createJob = useMutation({
    mutationFn: jobs.create,
    onSuccess: () => { inv(); toast.success(t('jobAction.job_created')) },
    onError: (err) => toast.error(t('jobAction.create_job_failed', { message: err.message })),
  })

  const updateJob = useMutation({
    mutationFn: ({ id, data }: { id: number; data: Parameters<typeof jobs.update>[1] }) => jobs.update(id, data),
    onSuccess: () => { inv(); toast.success(t('jobAction.job_updated')) },
    onError: (err) => toast.error(t('jobAction.update_job_failed', { message: err.message })),
  })

  const cancelJob = useMutation({
    mutationFn: jobs.cancel,
    onSuccess: () => { inv(); toast.success(t('jobAction.job_cancelled')) },
    onError: (err) => toast.error(t('jobAction.cancel_job_failed', { message: err.message })),
  })

  const failJob = useMutation({
    mutationFn: jobs.fail,
    onSuccess: () => { inv(); toast.success(t('jobAction.job_marked_failed')) },
    onError: (err) => toast.error(t('jobAction.mark_job_failed_failed', { message: err.message })),
  })

  const deleteJob = useMutation({
    mutationFn: jobs.delete,
    onSuccess: () => { inv(); toast.success(t('jobAction.job_deleted')) },
    onError: (err) => toast.error(t('jobAction.delete_job_failed', { message: err.message })),
  })

  const repeatJob = useMutation({
    mutationFn: async (jobId: number) => jobs.repeat(jobId),
    onSuccess: (result) => {
      inv()
      toast.success(result.held_for_planned_load
        ? t('jobAction.held')
        : t('jobAction.job_duplicated'))
    },
    onError: (err) => toast.error(t('jobAction.repeat_job_failed', { message: err.message })),
  })

  const dispatchJob = useMutation({
    mutationFn: (target: DispatchTarget) => jobs.dispatch(targetId(target)),
    retry: false,
    onSuccess: (result, target) => {
      if (result.status?.phase !== 'refused' || result.status.message !== WAKING) {
        setDispatchFencedIds(previous => new Set(previous).add(targetId(target)))
      }
      inv()
      if (['refused', 'needs_reconciliation'].includes(result.status?.phase || '')) toast.error(plainRefusal(result.status?.message, () => isRackJob(queryClient, target), t) || t('jobAction.dispatch_refused_review_the_printer'), { duration: 15000 })
      else if (result.confirmation === 'accepted' || result.status?.phase === 'start_accepted') toast.success(
        withColorWarnings(t('jobAction.start_accepted_waiting_for_printer'), result.status?.color_warnings || result.color_warnings))
      else if (result.status?.phase === 'layer_observed') toast(t('jobAction.printer_layer_progress_was_observed'))
      else toast(t('jobAction.dispatch_is_unconfirmed_check_the'), { duration: 10000 })
    },
    onError: (err, target) => toast.error(t('jobAction.not_sent', { value: (plainRefusal(err.message, () => isRackJob(queryClient, target), t) || t('common.unknown_error')) }), { duration: 15000 }),
  })

  const approveJobMut = useMutation({
    mutationFn: approveJob,
    onSuccess: () => { inv(); toast.success(t('alert_type.job_approved')) },
    onError: (err) => toast.error(t('jobAction.approve_job_failed', { message: err.message })),
  })

  const rejectJobMut = useMutation({
    mutationFn: ({ jobId, reason }: { jobId: number; reason: string }) => rejectJob(jobId, reason),
    onSuccess: () => { inv(); toast.success(t('alert_type.job_rejected')) },
    onError: (err) => toast.error(t('jobAction.reject_job_failed', { message: err.message })),
  })

  const resubmitJobMut = useMutation({
    mutationFn: resubmitJob,
    onSuccess: () => { inv(); toast.success(t('jobAction.job_resubmitted')) },
    onError: (err) => toast.error(t('jobAction.resubmit_job_failed', { message: err.message })),
  })

  const bulkAction = useMutation({
    mutationFn: ({ ids, action, extra }: { ids: number[]; action: string; extra?: Record<string, unknown> }) =>
      bulkOps.jobs(ids, action, extra),
    onSuccess: (_, vars) => { inv(); toast.success(t('jobAction.bulk_completed', { action: bulkActionLabel(vars.action, t) })) },
    onError: (err, vars) => toast.error(t('jobAction.bulk_failed', { action: bulkActionLabel(vars.action, t), message: err.message })),
  })

  return {
    runSchedulerMut,
    createJob,
    updateJob,
    cancelJob,
    failJob,
    deleteJob,
    repeatJob,
    dispatchJob,
    dispatchFencedIds,
    dispatchingId: dispatchJob.isPending ? targetId(dispatchJob.variables) : null,
    approveJobMut,
    rejectJobMut,
    resubmitJobMut,
    bulkAction,
    queryClient,
  }
}
