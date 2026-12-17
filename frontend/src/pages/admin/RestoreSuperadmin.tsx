import { useTranslation } from '../../contexts/I18nContext'
import { useRef, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { DialogSurface } from '../../components/ui'
import { users } from '../../api'

export default function RestoreSuperadmin({ user }: { user: { id: number; username: string } }) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const [open, setOpen] = useState(false)
  const [confirmation, setConfirmation] = useState('')
  const busy = useRef(false)
  const restore = useMutation({
    retry: false,
    mutationFn: () => users.restoreSuperadmin(user.id, confirmation),
    onSuccess: () => { setOpen(false); setConfirmation('') },
    onSettled: () => { busy.current = false; client.invalidateQueries({ queryKey: ['users'] }) },
  })
  const close = () => { if (!busy.current) { setOpen(false); setConfirmation(''); restore.reset() } }
  return <>
    <button onClick={() => setOpen(true)} disabled={restore.isPending} aria-label={t('restoreSuperadmin.restore_platform_super_admin_for_username', { username: user.username })}>{t('restoreSuperadmin.restore_super_admin')}</button>
    {open && <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4">
      <DialogSurface role="dialog" aria-modal="true" aria-labelledby={`restore-title-${user.id}`} onEscape={close} className="w-full max-w-lg rounded-md bg-[var(--brand-card-bg)] p-6 space-y-4">
        <h2 id={`restore-title-${user.id}`}>{t('restoreSuperadmin.restore_platform_super_admin')}</h2>
        <p>{t('restoreSuperadmin.this_revokes_education_grants_ends_school_membership')}</p>
        <label className="block">{t('restoreSuperadmin.type_username_to_confirm', { username: user.username })}
          <input aria-label={t('restoreSuperadmin.confirm_target_username')} value={confirmation} onChange={event => setConfirmation(event.target.value)} disabled={restore.isPending} className="block w-full bg-[var(--brand-input-bg)] p-2" />
        </label>
        {restore.isError && <p role="alert">{restore.error.message}</p>}
        <button onClick={close} disabled={restore.isPending}>{t('common.cancel')}</button>
        <button disabled={confirmation !== user.username || restore.isPending} onClick={() => { if (!busy.current && confirmation === user.username) { busy.current = true; restore.mutate() } }}>{restore.isPending ? t('restoreSuperadmin.restoring') : t('restoreSuperadmin.restore_account')}</button>
      </DialogSurface>
    </div>}
  </>
}
