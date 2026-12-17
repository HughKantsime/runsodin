import { useTranslation } from '../../contexts/I18nContext'
import { useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { fetchAPI } from '../../api/client'
import { canDo } from '../../permissions'

type Props = { jobId: number; printId?: number; status: string; blocked?: boolean; onCorrected?: () => void }

export default function OutcomeCorrection(props: Props) {
  if (props.blocked || !props.jobId || props.status !== 'failed' || !canDo('jobs.edit')) return null
  return <CorrectionControl {...props} />
}

function CorrectionControl({ jobId, printId, status, onCorrected }: Props) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const target = 'cancelled'
  return <span>
    <button type="button" disabled={pending} onClick={async () => {
      if (pending || !canDo('jobs.edit')) return
      setPending(true); setError('')
      try {
        await fetchAPI(`/jobs/${jobId}/outcome`, { method: 'POST', body: JSON.stringify({ status: target, from_status: status, print_id: printId }) })
        for (const key of ['jobs', 'archives', 'print-jobs', 'recent-terminal-jobs']) void client.invalidateQueries({ queryKey: [key] })
        onCorrected?.()
      } catch (failure: any) { setError(failure.message || t('jobRun.outcome_correction_failed')) }
      finally { setPending(false) }
    }}>{pending ? t('jobRun.saving_outcome') : t('jobRun.correct_outcome_to_cancelled')}</button>
    {error && <span role="alert">{error}</span>}
  </span>
}
