import { useTranslation } from '../../contexts/I18nContext'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { fetchAPI } from '../../api/client'
import { useOrg } from '../../contexts/OrgContext'
import { Button, Card } from '../ui'

type Progress = { state: string; total: number; done: number; not_available: number; skipped: number }
const path = '/print-files/plates/backfill'
const queryKey = ['slice-facts-backfill']

export default function SliceFactsBackfill() {
  const { t } = useTranslation()
  const stateLabel = (code: string) => {
    switch (code) {
      case 'idle': return t('sliceFactsBackfill.idle')
      case 'running': return t('troubleshootingPanel.running')
      case 'complete': return t('sliceFactsBackfill.complete')
      case 'failed': return t('jobEvent.failed')
      case 'interrupted': return t('sliceFactsBackfill.interrupted')
      default: return code
    }
  }
  const { isAdmin } = useOrg()
  const client = useQueryClient()
  const progress = useQuery({ queryKey, queryFn: () => fetchAPI<Progress>(path), enabled: isAdmin,
    refetchInterval: query => query.state.data?.state === 'running' ? 1500 : false })
  const start = useMutation({ mutationFn: () => fetchAPI<Progress>(path, { method: 'POST' }),
    onSuccess: state => client.setQueryData(queryKey, state),
    onError: () => client.invalidateQueries({ queryKey }) })
  if (!isAdmin) return null
  const state = progress.data
  return <Card padding="lg" className="mb-4">
    <h2 className="text-lg font-semibold">{t('sliceFactsBackfill.library_slice_facts')}</h2>
    <Button onClick={() => start.mutate()} disabled={start.isPending || state?.state === 'running'}>{t('sliceFactsBackfill.read_slice_facts_for_older_files')}</Button>
    {state && state.state !== 'idle' && <p role="status">{state.state === 'complete' && !state.total
      ? t('sliceFactsBackfill.every_supported_file_has_already_been_checked') : t('sliceFactsBackfill.state_done_of_count_files_checked_unavailable', { state: stateLabel(state.state), done: state.done, count: state.total, unavailable: state.not_available })}
      {state.skipped > 0 && <> {t('sliceFactsBackfill.skipped', { count: state.skipped })}</>}</p>}
    {(start.error || progress.error) && <p role="alert">{(start.error || progress.error)?.message}</p>}
  </Card>
}
