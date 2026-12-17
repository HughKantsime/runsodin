import { useTranslation } from '../../contexts/I18nContext'
import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { jobs } from '../../api'
import { canDo } from '../../permissions'
import type { Job } from '../../types'
import { Button, Modal } from '../ui'

export default function JobNoStart({ job, inTimeline = false }: { job: Job; inTimeline?: boolean }) {
  const { t } = useTranslation()
  if (!job.hold || !['pending', 'scheduled'].includes(job.status) || !job.no_start_state || !canDo('jobs.cancel')) return null
  if (job.no_start_state === 'recorded') return <p className="text-sm" role="status">
    {t('start.recorded')}{' '}
    {inTimeline && <a className="underline" href={`/jobs?job=${job.id}`}>{t('start.open')}</a>}
  </p>
  return <CheckStart jobId={job.id} />
}

function CheckStart({ jobId }: { jobId: number }) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const [open, setOpen] = useState(false)
  const [checked, setChecked] = useState(false)
  const save = useMutation({
    mutationFn: () => jobs.recordNoStart(jobId),
    onSuccess: () => {
      setOpen(false)
      client.invalidateQueries({ queryKey: ['jobs'] })
      client.invalidateQueries({ queryKey: ['job', jobId] })
    },
  })
  return <div className="text-sm">
    <p>{t('start.no_start')}</p>
    <Button size="sm" variant="tertiary" onClick={() => { setChecked(false); save.reset(); setOpen(true) }}>{t('start.did_not')}</Button>
    <Modal closeLabel={t('common.close')} isOpen={open} onClose={() => { if (!save.isPending) setOpen(false) }} title={t('start.verify', { id: jobId })} size="sm">
      <div className="space-y-4">
        <label className="flex items-start gap-2">
          <input type="checkbox" checked={checked} onChange={e => setChecked(e.target.checked)} />
          {t('start.attest')}
        </label>
        {save.isError && <p role="alert">{save.error.message}</p>}
        <Button disabled={!checked || save.isPending} onClick={() => save.mutate()}>{t('start.record')}</Button>
      </div>
    </Modal>
  </div>
}
