import { ReleaseHold } from './JobAmsMapping'
import { useTranslation } from '../../contexts/I18nContext'
import { useEffect, useState, type SyntheticEvent } from 'react'
import { createPortal } from 'react-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import type { ApiError } from '../../api/client'
import { jobs, printers } from '../../api'
import { canDo } from '../../permissions'
import type { Job } from '../../types'
import FilePrintRecord from './FilePrintRecord'
import { Button, Modal } from '../ui'

type Props = { holdExplained?: boolean; job: Job; printerName?: string; onUpdated?: () => void }

export default function ManualRun({ job, printerName, onUpdated, holdExplained }: Props) {
  const { t } = useTranslation()
  const [dialog, setDialog] = useState<string | null>(null)
  const starting = job.status === 'pending' || job.status === 'scheduled'
  if (starting && job.hold) return <>
    {!holdExplained && <span className="text-xs">{t('waiting.hold')}</span>}
    <ReleaseHold jobId={job.id} loads={job.ams_preview?.planned_loads} onUpdated={onUpdated} />
  </>
  if (starting ? !canDo('jobs.start') : job.status !== 'printing' || !canDo('jobs.complete')) return null
  const label = starting ? t('jobRun.start_by_hand') : t('jobRun.mark_complete')
  const stop = (event: SyntheticEvent) => event.stopPropagation()
  return <span className="contents" onClick={stop} onChange={stop} onSubmit={stop}>
    <Button type="button" size="sm" variant="secondary" onClick={() => setDialog(label)}>{label}</Button>
    {dialog === label && createPortal(<RunDialog key={label} job={job} starting={starting} label={label}
      printerName={printerName} onUpdated={onUpdated} close={() => setDialog(null)} />, document.body)}
  </span>
}

function RunDialog({ job, printerName, onUpdated, starting, label, close }: Props & {
  starting: boolean; label: string; close: () => void
}) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const [choice, setChoice] = useState(job.printer_id ?? '')
  const fleet = useQuery({ queryKey: ['printers', 'active'], queryFn: () => printers.list(true), enabled: starting })
  const printer = fleet.data?.find(p => p.id === Number(choice) && p.is_active)
  const previewKey = ['manual-run-preview', job.id, printer?.id]
  const preview = useQuery({
    queryKey: previewKey,
    queryFn: ({ signal }) => printer ? jobs.manualPreview(job.id, printer.id, signal) : jobs.get(job.id),
    staleTime: 0,
    gcTime: 0,
    refetchOnMount: 'always',
    refetchOnWindowFocus: 'always',
    refetchInterval: printer ? 10_000 : false,
    enabled: starting && (!choice || !!printer),
  })
  const { refetch } = preview
  useEffect(() => {
    if (!starting || !printer) return
    const refresh = () => { void refetch({ cancelRefetch: false }) }
    window.addEventListener('focus', refresh)
    return () => window.removeEventListener('focus', refresh)
  }, [starting, printer, refetch])
  const ready = preview.isSuccess && preview.fetchStatus === 'idle'
  const save = useMutation({
    mutationFn: () => starting ? jobs.startByHand(job.id, printer!.id, preview.data?.manual_print_id ?? undefined) : jobs.complete(job.id),
    onError: (error: ApiError) => {
      if (starting && error.status === 409) void refetch()
    },
    onSuccess: () => {
      close()
      for (const queryKey of [['orders'], ['jobs'], ['job', job.id], ['timeline'], ['printers'], ['print-jobs'], ['spools'], ['stats']]) {
        void client.invalidateQueries({ queryKey })
      }
      onUpdated?.()
    },
  })
  const name = job.printer?.name || printerName || (job.printer_id ? t('jobs.printer_id', { id: job.printer_id }) : null)
  return <Modal isOpen title={`${label} · ${job.display_name || job.item_name || t('jobs.id', { id: job.id })}`} size="sm"
    onClose={() => { if (!save.isPending) close() }}>
    <form className="space-y-4" onSubmit={event => {
      event.preventDefault()
      if (save.isPending) return
      if (starting) {
        const current = client.getQueryState(previewKey)
        if (!printer || !ready || current?.status !== 'success' || current.fetchStatus !== 'idle' ||
            current.data !== preview.data) return
      }
      save.mutate()
    }}>
      {starting ? <>
        <label className="block">{t('common.printer')}
          <select required className="block min-h-11 w-full rounded border p-2 bg-[var(--brand-input-bg)]" value={printer?.id ?? ''}
            disabled={save.isPending} onChange={e => { setChoice(e.target.value); save.reset() }}>
            <option value="">{t('jobRun.choose_a_printer')}</option>
            {fleet.data?.filter(p => p.is_active).map(p => <option key={p.id} value={p.id}>{p.nickname || p.name}</option>)}
          </select>
        </label>
        {fleet.isLoading && <p role="status">{t('floor.loading')}</p>}
        {fleet.isSuccess && !fleet.data.some(p => p.is_active) && <p>{t('jobRun.no_active_printers_are_available')}</p>}
        {fleet.isError && <p role="alert">{fleet.error.message}</p>}
        <p>{t('jobRun.manual')}</p>
        {preview.isSuccess && <FilePrintRecord record={preview.data.file_print_record} showPrinter={!!printer} />}
        {preview.isError && <p role="alert">{preview.error.message}</p>}
        {ready && preview.data?.manual_print_name && <p>{t('jobRun.detected', { manual_print_name: preview.data.manual_print_name })}</p>}
      </> : <p>{name ? t('jobRun.deduct', { name }) :
        t('jobRun.unassigned')}</p>}
      {save.isError && <p role="alert">{save.error.message}</p>}
      <div className="flex flex-wrap gap-2">
        <Button type="submit" disabled={save.isPending || (starting && (!printer || !ready))}>{label}</Button>
        <Button type="button" variant="secondary" disabled={save.isPending} onClick={close}>{t('common.cancel')}</Button>
      </div>
    </form>
  </Modal>
}
