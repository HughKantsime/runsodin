import { requestMessage } from '../../i18n/requestError'
import { useTranslation } from '../../contexts/I18nContext'
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { printFilePlates } from '../../api/printFilePlates'
import { jobs } from '../../api/jobs'
import { canDo } from '../../permissions'
import { parseServerDate } from '../../utils/shared'

export default function CompletedFileJobs({ fileId }: { fileId: number }) {
  const { t, formatLocale } = useTranslation()
  const [open, setOpen] = useState(false)
  const permitted = canDo('jobs.create')
  const client = useQueryClient()
  const history = useQuery({ queryKey: ['completed-file-jobs', fileId], queryFn: () => printFilePlates.completedJobs(fileId), enabled: permitted && open })
  const repeat = useMutation({
    mutationFn: (jobId: number) => jobs.repeat(jobId),
    onSuccess: () => client.invalidateQueries({ queryKey: ['jobs'] }),
  })
  if (!permitted) return null
  return <details className="mt-4 text-sm" onToggle={e => setOpen(e.currentTarget.open)}>
    <summary className="cursor-pointer">{t('jobs.again')}</summary>
    {open && <div className="mt-2 space-y-2">
      {history.isLoading && <p role="status">{t('library.loading_completed_prints')}</p>}
      {history.isError && <p role="alert">{t('library.could_not_load_completed_prints')}</p>}
      {history.data?.length === 0 && <p>{t('library.no_completed_jobs_linked_to_this')}</p>}
      {history.data?.map(job => <div key={job.id} className="flex flex-wrap gap-2 items-center">
        <span>{job.printer_name} · {job.actual_end ? parseServerDate(job.actual_end).toLocaleString(formatLocale) : t('library.date_unknown')} · {job.plate_index == null ? t('library.plate_unknown') : t('library.plate_number', { number: job.plate_index + 1 })}</span>
        <span>{job.ams_mapping?.length ? t('library.filament_slots_value', { value: job.ams_mapping.map(n => n < 0 ? t('library.unused') : n + 1).join(t.locale === 'ja' ? '、' : ', ') }) : t('library.no_saved_slot_mapping')}</span>
        <button disabled={repeat.isPending} onClick={() => repeat.mutate(job.id)}>{t('library.repeat_job_id', { id: job.id })}</button>
      </div>)}
      {repeat.isError && <p role="alert">{requestMessage(repeat.error, t)}</p>}
      {repeat.data && <p role="status">{t('library.queued_again_as_job_new_job', { new_job_id: repeat.data.new_job_id })}{repeat.data.held_for_planned_load && t('library.on_hold_for_filament_loading')}</p>}
    </div>}
  </details>
}
