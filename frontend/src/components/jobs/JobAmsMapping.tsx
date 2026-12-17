import { useTranslation } from '../../contexts/I18nContext'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { jobs } from '../../api'
import { canDo } from '../../permissions'
import AmsMappingEditor, { RackSlotPreview, useAmsMapping, type AmsMapping } from '../shared/AmsMappingEditor'
import type { ArchiveAmsPreview } from '../../types/archive'

export function ReleaseHold({ jobId, loads = [], busy, onUpdated }: {
  jobId: number; loads?: string[]; busy?: boolean; onUpdated?: () => void
}) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const release = useMutation({ mutationFn: () => jobs.update(jobId, { hold: false }),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: ['job', jobId] })
      client.invalidateQueries({ queryKey: ['jobs'] })
      client.invalidateQueries({ queryKey: ['timeline'] })
      client.invalidateQueries({ queryKey: ['job-timeline', jobId] })
      onUpdated?.()
    },
    onError: () => { client.invalidateQueries({ queryKey: ['job', jobId] }) },
  })
  if (!canDo('jobs.edit')) return null
  return <>
    <button type="button" disabled={release.isPending || busy || loads.length > 0}
      onClick={event => { event.stopPropagation(); release.mutate() }}
      className="min-h-11 min-w-11 px-2 text-sm underline disabled:opacity-60">
      {loads.length ? t('jobMapping.release_details', { value: loads.join('; ') }) : t('jobMapping.release_hold')}
    </button>
    {release.isError && <p role="alert">{release.error.message || t('jobMapping.could_not_release_hold')}</p>}
  </>
}

export default function JobAmsMapping({ job }: { job: {
  id: number; status: string; hold?: boolean | null; printer_id?: number | null; ams_mapping?: number[] | null;
  ams_preview?: ArchiveAmsPreview | null; ams_mapping_editable?: boolean;
} }) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const revision = job.ams_preview?.ams_file_revision
  const selection = useAmsMapping(job.ams_preview, `${job.id}:${job.printer_id}:${revision ?? ''}:${JSON.stringify(job.ams_mapping)}`, job.ams_mapping)
  const save = useMutation({ mutationFn: (mapping: AmsMapping | null) => jobs.update(job.id, { ams_mapping: mapping, ...(mapping && revision ? { ams_file_revision: revision } : {}) }),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: ['job', job.id] })
      client.invalidateQueries({ queryKey: ['jobs'] })
      client.invalidateQueries({ queryKey: ['job-timeline', job.id] })
    },
  })
  const loads = job.ams_preview?.planned_loads ?? []
  const targetLabel = job.ams_preview?.rack_mapping ? t('tray.position') : t('tray.slot')
  const editable = canDo('jobs.edit') && job.ams_mapping_editable && ['pending', 'scheduled'].includes(job.status)
  return <section aria-label={t('jobMapping.job_ams_mapping')} className="rounded-md border border-[var(--brand-card-border)] p-4">
    <p className="text-sm">{t('jobMapping.saved_ams_mapping', { value: job.ams_mapping?.length ? job.ams_mapping.flatMap((slot, index) => slot < 0 ? [] : [t('jobMapping.filament', { value: index + 1, targetLabel, detail: slot + 1 })]).join(', ') : t('common.none') })}</p>
    {job.hold && loads.length > 0 && <p role="status">{t('jobMapping.planned', { value: loads.join('; ') })}</p>}
    {job.hold && ['pending', 'scheduled'].includes(job.status) && <ReleaseHold jobId={job.id} loads={loads} busy={save.isPending} />}
    {!editable && job.ams_preview?.rack_mapping && <RackSlotPreview preview={job.ams_preview} />}
    {editable && <>
      <AmsMappingEditor preview={job.ams_preview} planned={job.hold === true} {...selection} />
      <button type="button" disabled={save.isPending || !selection.value} onClick={() => save.mutate(selection.value!)} className="px-3 py-2 bg-[var(--brand-primary)] rounded text-sm">{t('jobMapping.save_ams_mapping')}</button>
      {job.ams_mapping != null && <button type="button" disabled={save.isPending} onClick={() => save.mutate(null)} className="px-3 py-2 text-sm">{t('jobMapping.clear_ams_mapping')}</button>}
    </>}
    {!job.ams_preview?.rack_mapping && job.ams_mapping == null && <p className="text-xs text-[var(--brand-text-muted)]">{t('jobMapping.requirements')}</p>}
    {save.isError && <p role="alert">{save.error.message || t('jobMapping.could_not_update_ams_mapping')}</p>}
    {save.isSuccess && <p role="status">{t('jobMapping.ams_mapping_saved')}</p>}
  </section>
}


export function JobAmsMappingPanel({ jobId }: { jobId: number }) {
  const { t } = useTranslation()
  const { data, isLoading, error } = useQuery({ queryKey: ['job', jobId], queryFn: () => jobs.get(jobId), refetchInterval: 5000 })
  if (isLoading) return <p role="status">{t('jobMapping.loading_job_mapping')}</p>
  if (error) return <p role="alert">{t('jobMapping.could_not_load_job_mapping')}</p>
  return data ? <JobAmsMapping job={data} /> : null
}
