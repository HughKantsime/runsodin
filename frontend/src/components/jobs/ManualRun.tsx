import { useState } from 'react'
import { createPortal } from 'react-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { jobs, printers } from '../../api'
import { canDo } from '../../permissions'
import type { Job } from '../../types'
import { Button, Modal } from '../ui'

type Props = { job: Job; printerName?: string; onUpdated?: () => void }

export default function ManualRun({ job, printerName, onUpdated }: Props) {
  const [dialog, setDialog] = useState<string | null>(null)
  const starting = job.status === 'pending' || job.status === 'scheduled'
  if (starting ? !canDo('jobs.start') : job.status !== 'printing' || !canDo('jobs.complete')) return null
  const label = starting ? 'Start by hand' : 'Mark complete'
  return <>
    <Button type="button" size="sm" variant="secondary" onClick={() => setDialog(label)}>{label}</Button>
    {dialog === label && createPortal(<RunDialog key={label} job={job} starting={starting} label={label}
      printerName={printerName} onUpdated={onUpdated} close={() => setDialog(null)} />, document.body)}
  </>
}

function RunDialog({ job, printerName, onUpdated, starting, label, close }: Props & {
  starting: boolean; label: string; close: () => void
}) {
  const client = useQueryClient()
  const [choice, setChoice] = useState(job.printer_id ?? '')
  const fleet = useQuery({ queryKey: ['printers', 'active'], queryFn: () => printers.list(true), enabled: starting })
  const printer = fleet.data?.find(p => p.id === Number(choice) && p.is_active)
  const preview = useQuery({
    queryKey: ['manual-run-preview', job.id, printer?.id],
    queryFn: () => jobs.manualPreview(job.id, printer!.id),
    enabled: starting && !!printer,
  })
  const save = useMutation({
    mutationFn: () => starting ? jobs.startByHand(job.id, printer!.id, preview.data?.manual_print_id ?? undefined) : jobs.complete(job.id),
    onSuccess: () => {
      close()
      for (const queryKey of [['jobs'], ['job', job.id], ['timeline'], ['printers'], ['print-jobs'], ['spools'], ['stats']]) {
        void client.invalidateQueries({ queryKey })
      }
      onUpdated?.()
    },
  })
  const name = job.printer?.name || printerName || (job.printer_id ? `printer #${job.printer_id}` : null)
  return <Modal isOpen title={`${label} · ${job.display_name || job.item_name || 'Job ' + job.id}`} size="sm"
    onClose={() => { if (!save.isPending) close() }}>
    <form className="space-y-4" onSubmit={event => {
      event.preventDefault()
      if (!save.isPending && (!starting || (printer && preview.isSuccess))) save.mutate()
    }}>
      {starting ? <>
        <label className="block">Printer
          <select required className="block w-full rounded border p-2 bg-[var(--brand-input-bg)]" value={printer?.id ?? ''}
            disabled={save.isPending} onChange={e => { setChoice(e.target.value); save.reset() }}>
            <option value="">Choose a printer</option>
            {fleet.data?.filter(p => p.is_active).map(p => <option key={p.id} value={p.id}>{p.nickname || p.name}</option>)}
          </select>
        </label>
        {fleet.isLoading && <p role="status">Loading printers…</p>}
        {fleet.isSuccess && !fleet.data.some(p => p.is_active) && <p>No active printers are available.</p>}
        {fleet.isError && <p role="alert">{fleet.error.message}</p>}
        <p>ODIN will not send this file. Start the print at the printer.</p>
        {preview.isError && <p role="alert">{preview.error.message}</p>}
        {preview.data?.manual_print_name && <p>ODIN sees {preview.data.manual_print_name} printing on this printer and will count it as this job.</p>}
      </> : <p>{name ? `Filament is deducted from the spools loaded on ${name} and the order is updated.` :
        'This job has no assigned printer. Its order will be updated.'}</p>}
      {save.isError && <p role="alert">{save.error.message}</p>}
      <div className="flex flex-wrap gap-2">
        <Button type="submit" disabled={save.isPending || (starting && (!printer || !preview.isSuccess))}>{label}</Button>
        <Button type="button" variant="secondary" disabled={save.isPending} onClick={close}>Cancel</Button>
      </div>
    </form>
  </Modal>
}
