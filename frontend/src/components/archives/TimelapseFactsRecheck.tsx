import { useTranslation } from '../../contexts/I18nContext'
import { requestMessage } from '../../i18n/requestError'
import type { Translate } from '../../i18n/translate'
import { useEffect, useRef, useState } from 'react'
import { timelapses } from '../../api'
import type { RecordingFolder, TimelapseRecheckPage } from '../../api/cameras'
import Button from '../ui/Button'

function resultLabel(result: TimelapseRecheckPage['results'][number], t: Translate) {
  const status = result.status
  if (status === 'refused') return t('tl.denied', { reason: recheckReason(result.reason, t) })
  if (status === 're-admitted') return result.changed ? t('tl.admitted') : t('tl.unchanged')
  return status
}

// Only fixed recheck_facts codes are labels. Keep server sentences and field names intact.
function recheckReason(reason: string, t: Translate) {
  switch (reason) {
    case 'platform_admin_required': return t('tl.reason_platform_admin_required')
    case 'source_reference_limit': return t('tl.reason_source_reference_limit')
    case 'dependent_writer_active': return t('tl.reason_dependent_writer_active')
    case 'source_reference_changed': return t('tl.reason_source_reference_changed')
    case 'source_reference_facts_differ': return t('tl.reason_source_reference_facts_differ')
    case 'root_changed': return t('tl.reason_root_changed')
    case 'parent_facts_missing': return t('tl.reason_parent_facts_missing')
    case 'parent_changed': return t('tl.reason_parent_changed')
    case 'file_changed_during_verification': return t('tl.reason_file_changed_during_verification')
    case 'publication_changed': return t('tl.reason_publication_changed')
    case 'digest_mismatch': return t('tl.reason_digest_mismatch')
    case 'selection_limit': return t('tl.reason_selection_limit')
    case 'writer_active': return t('tl.reason_writer_active')
    case 'admission_or_io_refused': return t('tl.reason_admission_or_io_refused')
    case 'unknown_authority': return t('tl.reason_unknown_authority')
    case 'ownership_changed': return t('tl.reason_ownership_changed')
    case 'phase_uncertain': return t('tl.reason_phase_uncertain')
    case 'manifest_limit': return t('tl.reason_manifest_limit')
    case 'object_changed': return t('tl.reason_object_changed')
    default: return reason.startsWith('facts_differ:') ? t('tl.facts', { fields: reason.slice('facts_differ:'.length) }) : reason
  }
}

type Props = { current: () => boolean; onComplete: () => void }
export default function TimelapseFactsRecheck({ current, onComplete }: Props) {
  const { t } = useTranslation()
  const [page, setPage] = useState<TimelapseRecheckPage | null>(null)
  const [pending, setPending] = useState(false), [error, setError] = useState('')
  const [selected, setSelected] = useState(''), [confirmed, setConfirmed] = useState(false)
  const controller = useRef<AbortController | null>(null)
  useEffect(() => () => { controller.current?.abort() }, [])
  async function confirm(folder: RecordingFolder) {
    if (!current() || controller.current || selected !== folder.version) return
    const abort = new AbortController()
    controller.current = abort
    setPending(true)
    setError('')
    setConfirmed(false)
    try {
      await timelapses.confirmFolder(folder, abort.signal)
      if (abort.signal.aborted || !current()) return
      setPage(previous => previous && { ...previous, folders: previous.folders?.filter(f => f.version !== folder.version) })
      setConfirmed(true)
      onComplete()
    } catch (error) {
      if (!abort.signal.aborted && current()) {
        setError(error instanceof Error && 'status' in error && error.status === 409
          ? requestMessage(error, t) || t('tl.folder_error') : t('tl.folder_error'))
      }
    } finally {
      if (!abort.signal.aborted && current()) {
        controller.current = null
        setPending(false)
        setSelected('')
      }
    }
  }
  async function recheck(afterId = 0) {
    if (!current() || controller.current) return
    const abort = new AbortController(); controller.current = abort
    setPending(true); setError(''); setConfirmed(false); setSelected(''); setPage(null)
    try {
      const result = await timelapses.recheckFacts({ all_ready: true }, afterId, abort.signal)
      if (abort.signal.aborted || !current()) return
      setPage(result); onComplete()
    } catch (err) {
      if (!abort.signal.aborted && current()) setError(t('tl.recheck_error', {
        message: err instanceof Error ? requestMessage(err, t)! : t('tl.recheck_unavailable'),
      }))
    } finally {
      if (!abort.signal.aborted && current()) { controller.current = null; setPending(false) }
    }
  }
  return <section aria-label={t('tl.recheck_title')} className="border border-[var(--brand-card-border)] rounded-lg p-4 space-y-2">
    <p className="text-sm text-[var(--brand-text-muted)]">{t('tl.recheck_help')}</p>
    <Button variant="secondary" loading={pending && !selected} disabled={pending} onClick={() => recheck()}>{t('tl.recheck')}</Button>
    {error && <p role="alert">{error}</p>}
    <div role="status" aria-live="polite">
      {confirmed && <p>{t('tl.folder_saved')}</p>}
      {pending && !selected && <p>{t('tl.rechecking')}</p>}
      {page && <>
        {!page.results.length && <p>{t('tl.none_ready')}</p>}
        <ul>{page.results.map(result => <li key={result.timelapse_id}>{t('tl.recheck_result', {
          id: result.timelapse_id,
          result: resultLabel(result, t),
        })}</li>)}</ul>
      </>}
    </div>
    {page?.folders?.map(folder => <div key={folder.version} className="space-y-2 text-sm [overflow-wrap:anywhere]">
      <label className="flex items-start gap-2">
        <input type="checkbox" className="mt-1" disabled={pending} checked={selected === folder.version}
          onChange={event => setSelected(event.target.checked ? folder.version : '')} />
        <span>{t('tl.folder_check', { folder: folder.folder, id: folder.timelapse_id })}</span>
      </label>
      <Button variant="secondary" loading={pending && selected === folder.version} disabled={pending || selected !== folder.version}
        onClick={() => confirm(folder)}>{t('tl.folder_confirm')}</Button>
    </div>)}
    {page?.next_after_id != null && <Button variant="secondary" disabled={pending} onClick={() => recheck(page.next_after_id!)}>{t('tl.next_batch')}</Button>}
  </section>
}
