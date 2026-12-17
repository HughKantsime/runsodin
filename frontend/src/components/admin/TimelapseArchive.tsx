import { useTranslation } from '../../contexts/I18nContext'
import { requestMessage } from '../../i18n/requestError'
import type { Translate } from '../../i18n/translate'
import { renderNamed } from '../../i18n/renderNamed'
import { byteCount, displayNumber } from '../archives/timelapseLabels'
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { FolderArchive } from 'lucide-react'
import type { ApiError } from '../../api/client'
import { timelapseArchive } from '../../api/system'
import { getCurrentUser } from '../../permissions'
import { Button, Card } from '../ui'

const queryKey = ['timelapse-archive']
function folderLabel(folder: string, t: Translate) {
  switch (folder) {
    case 'not_set': return t('farmConfig.not_set')
    case 'offline': return t('tl.folder_offline')
    case 'ready': return t('tl.folder_ready')
    default: return folder
  }
}

export default function TimelapseArchive() {
  const user = getCurrentUser()
  if (user?.role !== 'admin' || user.group_id != null) return null
  return <ArchiveSettings />
}

function ArchiveSettings() {
  const { t, formatLocale } = useTranslation()
  const client = useQueryClient()
  const [draft, setDraft] = useState<{ enabled: boolean; days: string; remove: boolean }>()
  const [accepted, setAccepted] = useState('')
  const unlisted = useMutation({ mutationFn: timelapseArchive.unlisted, retry: false })
  const [confirmed, setConfirmed] = useState(false)
  const query = useQuery({ queryKey, queryFn: timelapseArchive.get, retry: false, refetchInterval: 60000 })
  const save = useMutation({
    mutationFn: timelapseArchive.set, retry: false,
    onSettled: () => setConfirmed(false),
    onSuccess: data => {
      client.setQueryData(queryKey, data)
      setDraft(undefined)
      setAccepted('')
    },
    onError: () => client.invalidateQueries({ queryKey }),
  })
  const data = query.data
  const values = draft ?? { enabled: data?.enabled ?? false, days: String(data?.days ?? 14), remove: !!data?.remove_original }
  const canRemove = typeof data?.eligible === 'number' && typeof data?.eligible_bytes === 'number'
  const removing = canRemove && values.enabled && values.remove
  const confirmation = removing && !data?.remove_original ? `${data?.eligible}:${data?.eligible_bytes}` : ''
  const error = save.error as ApiError | null
  const detail = error?.detail
  const sameDisk = values.enabled && error?.status === 409 && detail !== null && typeof detail === 'object'
    && 'code' in detail && detail.code === 'same_disk'
  const days = Number(values.days)
  const valid = values.days !== '' && Number.isInteger(days) && days >= 0 && days <= 3650
  return (
    <Card padding="lg" className="mb-4 md:mb-6">
      <h2 className="flex items-center gap-2 font-display text-lg font-semibold mb-4">
        <FolderArchive size={18} aria-hidden="true" className="text-[var(--brand-primary)]" />{t('tl.archive')}
      </h2>
      {query.isLoading && <p role="status">{t('tl.checking')}</p>}
      {query.isError && <p role="alert">{t('tl.check_error')} <Button variant="secondary" size="sm" onClick={() => query.refetch()}>{t('common.try_again')}</Button></p>}
      {data && <div className="space-y-3 text-sm">
        <p>{renderNamed(t('tl.folder'), { status: <strong>{folderLabel(data.folder, t)}</strong> })}</p>
        {data.folder === 'not_set' ? (
          <p className="[overflow-wrap:anywhere]">{t('tl.mount')}</p>
        ) : <>
          {data.message && <p role="alert">{data.message}</p>}
          <label className="flex items-center gap-2 font-medium">
            <input type="checkbox" checked={values.enabled} disabled={save.isPending || (!values.enabled && data.folder === 'offline')}
              onChange={event => { save.reset(); setAccepted(''); setConfirmed(false); setDraft({ ...values, enabled: event.target.checked }) }} />
            {t('tl.enable')}
          </label>
          <p>{t('tl.delete_copy')}</p>
          <label className="flex flex-wrap items-center gap-2">
            {renderNamed(t('tl.age', { count: days }), {
              days: <input className="w-24 rounded border bg-transparent px-2 py-1" type="number" min={0} max={3650}
                value={values.days} disabled={save.isPending}
                onChange={event => setDraft({ ...values, days: event.target.value })} />,
            })}
          </label>
          {canRemove && <>
            <label className="flex items-center gap-2 font-medium">
              <input type="checkbox" role="switch" checked={removing} disabled={!values.enabled || save.isPending}
                onChange={event => { setAccepted(''); setDraft({ ...values, remove: event.target.checked }) }} />
              {t('tl.remove')}
            </label>
            <p>{t('tl.only_copy')}</p>
            <p>{t('tl.wait')}</p>
            {confirmation && <label className="flex items-start gap-2">
              <input type="checkbox" checked={accepted === confirmation}
                onChange={event => setAccepted(event.target.checked ? confirmation : '')} />
              {t('tl.confirm_remove', {
                count: data.eligible!, number: displayNumber(data.eligible!, t), size: byteCount(data.eligible_bytes!, t),
              })}
            </label>}
          </>}
          {!valid && <p role="alert">{t('tl.invalid_days')}</p>}
          {save.isError && <p role="alert">{requestMessage(save.error, t) || t('tl.save_error')}</p>}
          {sameDisk && <label className="flex items-center gap-2">
            <input type="checkbox" checked={confirmed} onChange={event => setConfirmed(event.target.checked)} />
            {t('tl.same_disk')}
          </label>}
          <Button disabled={(!draft && !data.removal_paused) || !valid || save.isPending || query.isError || (sameDisk && !confirmed) || (!!confirmation && accepted !== confirmation)}
            onClick={() => save.mutate({ enabled: values.enabled, days, ...((removing || data.remove_original) && { remove_original: canRemove ? removing : data.remove_original }), ...(sameDisk && confirmed && { same_disk: true }) })}>
            {save.isPending ? t('common.saving') : t('tl.save')}
          </Button>
          {save.isSuccess && !draft && <p role="status">{t('tl.saved')}</p>}
          <dl className="divide-y divide-[var(--brand-card-border)]">
            {[
              ['verified', t('tl.verified'), data.verified.toLocaleString(formatLocale) + ' · ' + byteCount(data.bytes, t)],
              ['removed', t('tl.removed'), t('tl.freed', { removed: displayNumber(data.removed ?? 0, t), size: byteCount(data.freed_bytes ?? 0, t) })],
              ['waiting', t('tl.waiting'), displayNumber(data.waiting, t)],
              ['kept', t('tl.kept'), displayNumber(data.kept, t)],
              ['checking', t('tl.checking_restore'), displayNumber(data.checking ?? 0, t)],
              ['failed', t('tl.copy_failed'), displayNumber(data.failed, t)],
              ['last_run', t('tl.last_run'), data.last_run ? new Date(data.last_run).toLocaleString(formatLocale) : t('serial.never')],
            ].map(([key, title, value]) => <div key={key} className="flex flex-wrap justify-between gap-2 py-2">
              <dt>{title}</dt><dd className="tabular-nums">{value}</dd>
            </div>)}
          </dl>
          {data.archive_only > 0 && <p>{t('tl.archive_only', { count: data.archive_only, number: displayNumber(data.archive_only, t) })}</p>}
          <Button size="sm" variant="secondary" disabled={data.folder !== 'ready' || unlisted.isPending}
            onClick={() => unlisted.mutate()}>{t('tl.inspect')}</Button>
          {unlisted.isError && <p role="alert">{t('tl.inspect_error')}</p>}
          {unlisted.data && <>
            <p>{t('tl.unlisted', { count: unlisted.data.count, number: displayNumber(unlisted.data.count, t) })}</p>
            <ul className="[overflow-wrap:anywhere]">{unlisted.data.files.map(name => <li key={name}>{name}</li>)}</ul>
          </>}
          {data.reasons.map(reason => <p key={reason}>{reason}</p>)}
          {data.removal_paused && <p>{t('tl.paused')}</p>}
        </>}
        {data.delete_pending > 0 && <p>{t('tl.pending', { count: data.delete_pending, number: displayNumber(data.delete_pending, t) })}</p>}
      </div>}
    </Card>
  )
}
