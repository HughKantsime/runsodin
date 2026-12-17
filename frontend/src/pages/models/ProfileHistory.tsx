import { requestMessage } from '../../i18n/requestError'
import { useTranslation } from '../../contexts/I18nContext'
import PageState from '../../components/ui/PageState'
import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { profilesApi } from '../../api'
import { Modal } from '../../components/ui'
import ConfirmModal from '../../components/shared/ConfirmModal'

interface Props { profile: {id:number;name:string}; canEdit:boolean; onClose:()=>void }

export default function ProfileHistory({profile,canEdit,onClose}:Props) {
  const { t } = useTranslation()
  const cache=useQueryClient()
  const [draft,setDraft]=useState<string|null>(null)
  const [note,setNote]=useState('')
  const [compare,setCompare]=useState<number|null>(null)
  const [restore,setRestore]=useState<number|null>(null)
  const [message,setMessage]=useState('')
  const [failure,setFailure]=useState('')
  const current=useQuery({queryKey:['profile-content',profile.id],queryFn:()=>profilesApi.get(profile.id)})
  const history=useQuery({queryKey:['profile-history',profile.id],queryFn:()=>profilesApi.revisions(profile.id)})
  const rows=history.data||[]
  const latest=rows[0]?.revision_number
  const diff=useQuery({queryKey:['profile-diff',profile.id,compare,latest],queryFn:()=>profilesApi.diffRevisions(profile.id,compare!,latest!),enabled:compare!==null&&latest!==undefined})
  useEffect(()=>{if(draft===null&&current.isSuccess&&!current.isFetching&&typeof current.data?.raw_content==='string')setDraft(current.data.raw_content)},[current.data,current.isSuccess,current.isFetching,draft])
  async function refresh() {
    await Promise.all([
      cache.invalidateQueries({queryKey:['profile-content',profile.id]}),
      cache.invalidateQueries({queryKey:['profile-history',profile.id]}),
      cache.invalidateQueries({queryKey:['profiles']}),
    ])
  }
  const save=useMutation({mutationFn:()=>profilesApi.createRevision(profile.id,draft!,note),onSuccess:async result=>{
    await refresh();setNote('');setCompare(null);setMessage(t('library.revision_revision_number_saved', { revision_number: result.revision_number }));setFailure('')
  },onError:(error:Error)=>{setFailure(requestMessage(error, t)||t('library.unable_to_save_revision'));setMessage('')}})
  const revert=useMutation({mutationFn:(number:number)=>profilesApi.revertRevision(profile.id,number),onSuccess:async result=>{
    await refresh();setDraft(null);setNote('');setCompare(null);setMessage(t('library.revision_revision_number_saved_from_restored', { revision_number: result.revision_number }));setFailure('')
  },onError:(error:Error)=>{setFailure(requestMessage(error, t)||t('library.unable_to_restore_revision'));setMessage('')}})
  const busy=save.isPending||revert.isPending
  const ready=!current.isPending&&!history.isPending&&!current.isError&&!history.isError&&draft!==null
  const changed=draft!==current.data?.raw_content
  const button='px-3 py-2 rounded-md border border-[var(--brand-card-border)] text-sm disabled:opacity-50'
  return <>
    <Modal isOpen onClose={()=>{if(!busy)onClose()}} title={t('library.history_name', { name: profile.name })} size="xl" mobileSheet={false}>
      <p className="text-sm text-[var(--brand-muted)] mb-4">{t('library.saved_content_versions_restoring_creates_a')}</p>
      {current.isPending||history.isPending ? <p role="status">{t('library.loading_profile_history')}</p> : current.isError||history.isError ? <PageState kind="error" role="alert">
        <p>{t('library.unable_to_load_profile_history')}</p><button className={button} onClick={()=>{current.refetch();history.refetch()}}>{t('library.retry_history')}</button>
      </PageState> : <>
        <label className="block text-sm mb-2" htmlFor="profile-history-content">{t('library.current_profile_content')}</label>
        <textarea id="profile-history-content" value={draft??''} readOnly={!canEdit} disabled={busy} onChange={event=>{setDraft(event.target.value);setMessage('')}} rows={8} className="w-full min-w-0 rounded-md bg-[var(--brand-input-bg)] p-3 text-sm font-mono border border-[var(--brand-card-border)]" />
        {canEdit&&<div className="mt-3">
          <label className="block text-sm mb-1" htmlFor="profile-history-note">{t('library.change_notes')}</label>
          <input id="profile-history-note" value={note} maxLength={4000} disabled={busy} onChange={event=>setNote(event.target.value)} className="w-full rounded-md bg-[var(--brand-input-bg)] p-2 border border-[var(--brand-card-border)]" />
          <button className={`${button} mt-3`} disabled={!ready||!changed||busy} onClick={()=>{setFailure('');save.mutate()}}>{save.isPending?t('library.saving_revision'):t('library.save_revision_2')}</button>
        </div>}
        {message&&<p role="status" className="mt-3">{message}</p>}
        {failure&&<p role="alert" className="mt-3">{failure}</p>}
        <h3 className="font-medium mt-6 mb-3">{t('library.revision_history')}</h3>
        {rows.length===0?<p className="text-sm text-[var(--brand-muted)]">{t('library.no_saved_revisions_yet_the_first')}</p>:<ol className="space-y-3">
          {rows.map(row=><li key={row.id} className="p-3 rounded-md border border-[var(--brand-card-border)] break-words">
            <p className="font-medium">{t('library.revision_revision_number', { revision_number: row.revision_number })}</p><p className="text-sm text-[var(--brand-muted)]">{row.created_at||t('library.date_unavailable')} · {row.created_by===null?t('library.author_unavailable'):t('library.user_created_by', { created_by: row.created_by })}</p>
            {row.changelog&&<p className="text-sm my-2 whitespace-pre-wrap">{row.changelog}</p>}
            <div className="flex flex-wrap gap-2 mt-2">
              <button className={button} disabled={row.revision_number===latest||busy} onClick={()=>setCompare(row.revision_number)}>{t('library.compare_revision_revision_number', { revision_number: row.revision_number })}</button>
              {canEdit&&<button className={button} disabled={row.revision_number===latest||busy} onClick={()=>setRestore(row.revision_number)}>{t('library.restore_revision_revision_number', { revision_number: row.revision_number })}</button>}
            </div>
          </li>)}
        </ol>}
        {compare!==null&&<section className="mt-4" aria-label={t('library.revision_comparison')}>
          <h3 className="font-medium">{t('library.revision_compare_compared_with_value', { compare, value: latest! })}</h3>
          {diff.isPending?<p role="status">{t('library.loading_comparison')}</p>:diff.isError?<PageState kind="error" role="alert"><p>{t('library.unable_to_compare_revisions')}</p><button className={button} onClick={()=>diff.refetch()}>{t('library.retry_comparison')}</button></PageState>:<pre className="max-h-64 overflow-auto rounded-md bg-[var(--brand-input-bg)] p-3 text-xs">{diff.data?.diff||t('library.no_content_differences')}</pre>}
        </section>}
      </>}
    </Modal>
    <ConfirmModal open={restore!==null} title={t('library.restore_profile_content')} message={t('library.restore_revision_restore_your_current_saved', { restore })} confirmText={t('library.restore_content')} confirmVariant="success" onCancel={()=>setRestore(null)} onConfirm={()=>{if(restore!==null&&!busy){revert.mutate(restore);setRestore(null)}}}/>
  </>
}
