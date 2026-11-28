import { useState } from 'react'
import { useMutation, useQueryClient, type QueryClient } from '@tanstack/react-query'
import { withColorWarnings } from '../api/jobDispatch'
import { jobs, approveJob, rejectJob, resubmitJob, bulkOps } from '../api'
import { isH3C } from '../utils/shared'
import toast from 'react-hot-toast'


const REFUSAL_NEXT_STEP: Record<string, string> = {
  ams_mapping_required: 'To fix it: open the job with the pencil button and choose a filament slot for each colour.',
  printer_maintenance_hold: 'To fix it: release the maintenance hold on the printer page.',
  printer_busy: 'Wait for the printer to finish, then try again.',
}
const RACK_MAPPING_NEXT_STEP = 'To fix it: open the job with the pencil button and choose a filament position for each colour.'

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
export function plainRefusal(message: string | null | undefined, options?: { rack?: boolean } | (() => boolean)): string {
  if (!message) return ''
  const match = /^([a-z][a-z0-9_]{2,60}): ([\s\S]+)$/.exec(message.trim())
  if (!match) return message.trim()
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
  const queryClient = useQueryClient()
  const [dispatchFencedIds, setDispatchFencedIds] = useState<Set<number>>(() => new Set())
  const inv = () => queryClient.invalidateQueries({ queryKey: ['jobs'] })

  const runSchedulerMut = useMutation({
    mutationFn: () => import('../api').then(m => m.scheduler.run()),
    onSuccess: () => { inv(); queryClient.invalidateQueries({ queryKey: ['stats'] }); toast.success('Scheduler run complete') },
    onError: (err) => toast.error('Scheduler failed: ' + (err.message || 'Unknown error')),
  })

  const createJob = useMutation({
    mutationFn: jobs.create,
    onSuccess: () => { inv(); toast.success('Job created') },
    onError: (err) => toast.error('Create job failed: ' + err.message),
  })

  const updateJob = useMutation({
    mutationFn: ({ id, data }: { id: number; data: Parameters<typeof jobs.update>[1] }) => jobs.update(id, data),
    onSuccess: () => { inv(); toast.success('Job updated') },
    onError: (err) => toast.error('Update job failed: ' + err.message),
  })

  const startJob = useMutation({
    mutationFn: jobs.start,
    onSuccess: () => { inv(); toast.success('Job started') },
    onError: (err) => toast.error('Start job failed: ' + err.message),
  })

  const completeJob = useMutation({
    mutationFn: jobs.complete,
    onSuccess: () => { inv(); toast.success('Job completed') },
    onError: (err) => toast.error('Complete job failed: ' + err.message),
  })

  const cancelJob = useMutation({
    mutationFn: jobs.cancel,
    onSuccess: () => { inv(); toast.success('Job cancelled') },
    onError: (err) => toast.error('Cancel job failed: ' + err.message),
  })

  const failJob = useMutation({
    mutationFn: jobs.fail,
    onSuccess: () => { inv(); toast.success('Job marked failed') },
    onError: (err) => toast.error('Mark job failed failed: ' + err.message),
  })

  const deleteJob = useMutation({
    mutationFn: jobs.delete,
    onSuccess: () => { inv(); toast.success('Job deleted') },
    onError: (err) => toast.error('Delete job failed: ' + err.message),
  })

  const repeatJob = useMutation({
    mutationFn: async (jobId: number) => jobs.repeat(jobId),
    onSuccess: (result) => {
      inv()
      toast.success(result.held_for_planned_load
        ? 'Job duplicated and held for planned filament loading. Review the job’s planned load before releasing.'
        : 'Job duplicated')
    },
    onError: (err) => toast.error('Repeat job failed: ' + err.message),
  })

  const dispatchJob = useMutation({
    mutationFn: (target: DispatchTarget) => jobs.dispatch(targetId(target)),
    retry: false,
    onSuccess: (result, target) => {
      setDispatchFencedIds(previous => new Set(previous).add(targetId(target)))
      inv()
      if (['refused', 'needs_reconciliation'].includes(result.status?.phase || '')) toast.error(plainRefusal(result.status?.message, () => isRackJob(queryClient, target)) || 'Dispatch refused. Review the printer before trying again.', { duration: 15000 })
      else if (result.confirmation === 'accepted' || result.status?.phase === 'start_accepted') toast.success(
        withColorWarnings('Start accepted. Waiting for printer progress.', result.status?.color_warnings || result.color_warnings))
      else if (result.status?.phase === 'layer_observed') toast('Printer layer progress was observed for this attempt.')
      else toast('Dispatch is unconfirmed. Check the printer and recorded attempt before trying again.', { duration: 10000 })
    },
    onError: (err, target) => toast.error('Not sent: ' + (plainRefusal(err.message, () => isRackJob(queryClient, target)) || 'Unknown error'), { duration: 15000 }),
  })

  const approveJobMut = useMutation({
    mutationFn: approveJob,
    onSuccess: () => { inv(); toast.success('Job approved') },
    onError: (err) => toast.error('Approve job failed: ' + err.message),
  })

  const rejectJobMut = useMutation({
    mutationFn: ({ jobId, reason }: { jobId: number; reason: string }) => rejectJob(jobId, reason),
    onSuccess: () => { inv(); toast.success('Job rejected') },
    onError: (err) => toast.error('Reject job failed: ' + err.message),
  })

  const resubmitJobMut = useMutation({
    mutationFn: resubmitJob,
    onSuccess: () => { inv(); toast.success('Job resubmitted') },
    onError: (err) => toast.error('Resubmit job failed: ' + err.message),
  })

  const bulkAction = useMutation({
    mutationFn: ({ ids, action, extra }) => bulkOps.jobs(ids, action, extra),
    onSuccess: (_, vars) => { inv(); toast.success(`Bulk ${vars.action} completed`) },
    onError: (err, vars) => toast.error(`Bulk ${vars.action} failed: ${err.message}`),
  })

  return {
    runSchedulerMut,
    createJob,
    updateJob,
    startJob,
    completeJob,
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
