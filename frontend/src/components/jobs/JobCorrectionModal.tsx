import { useTranslation } from '../../contexts/I18nContext'
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Modal } from '../ui'

const identity = (user: any) => user ? JSON.stringify([user.id, user.role, user.group_id]) : ''

export default function JobCorrectionModal({ job, actor, onClose, onSubmit }: {
  job: any; actor: any; onClose: () => void;
  onSubmit: (id: number, details: any) => Promise<any>
}) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const owner = identity(actor)
  const [name, setName] = useState(job.item_name || '')
  const [quantity, setQuantity] = useState(String(job.quantity ?? ''))
  const [notes, setNotes] = useState(job.notes || '')
  const [date, setDate] = useState(job.due_date?.split('T')[0] || '')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const live = useRef(true)
  const sending = useRef(false)
  useEffect(() => {
    live.current = true
    const unsubscribe = client.getQueryCache().subscribe(event => {
      if (JSON.stringify(event.query.queryKey) === JSON.stringify(['auth', 'me']) &&
          identity(event.query.state.data) !== owner) {
        live.current = false; onClose()
      }
    })
    return () => { live.current = false; unsubscribe() }
  }, [client, owner, onClose])
  const current = () => live.current && identity(client.getQueryData(['auth', 'me'])) === owner &&
    Number.isInteger(actor?.id) && actor.id > 0 && Number.isInteger(actor?.group_id) && actor.group_id > 0 &&
    actor.group_id === job.charged_to_org_id && actor?.role === 'viewer' && actor?.id === job.submitted_by && job.status === 'rejected'
  async function save(event: FormEvent) {
    event.preventDefault()
    if (sending.current) return
    if (!current()) { onClose(); return }
    sending.current = true; setPending(true); setError('')
    try {
      await onSubmit(job.id, { item_name: name.trim(), quantity: Number(quantity), notes: notes || null,
        due_date: date ? `${date}T00:00:00Z` : null })
      if (current()) { void client.invalidateQueries({ queryKey: ['jobs'] }); onClose() }
    } catch (failure: any) {
      if (current()) setError(failure?.message || t('jobForm.correction_failed'))
    } finally {
      sending.current = false
      if (current()) setPending(false)
    }
  }
  if (!current()) return null
  return <Modal isOpen onClose={() => { if (!pending) onClose() }} title={t('jobForm.correct_rejected_submission')} size="md">
    <form onSubmit={save} className="space-y-4">
      <p>{t('jobForm.stays_rejected')}</p>
      <label className="block">{t('jobForm.item_name')}<input className="block w-full mt-1 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" aria-label={t('jobForm.item_name')} required maxLength={200} value={name} onChange={event => setName(event.target.value)} disabled={pending} /></label>
      <label className="block">{t('jobForm.quantity')}<input className="block w-full mt-1 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" aria-label={t('jobForm.quantity')} type="number" min={1} max={10000} required value={quantity} onChange={event => setQuantity(event.target.value)} disabled={pending} /></label>
      <label className="block">{t('jobForm.due')}<input className="block w-full mt-1 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" aria-label={t('jobForm.due')} type="date" value={date} onChange={event => setDate(event.target.value)} disabled={pending} /></label>
      <label className="block">{t('common.notes')}<textarea className="block w-full mt-1 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm" aria-label={t('common.notes')} maxLength={10000} value={notes} onChange={event => setNotes(event.target.value)} disabled={pending} /></label>
      {error && <p role="alert">{error}</p>}
      <button className="px-4 py-2 rounded-md bg-[var(--brand-input-bg)]" type="button" disabled={pending} onClick={onClose}>{t('common.cancel')}</button>
      <button className="ml-3 px-4 py-2 rounded-md bg-[var(--brand-primary)] disabled:opacity-50" type="submit" disabled={pending || !name.trim() || !Number.isInteger(Number(quantity)) || Number(quantity) < 1 || Number(quantity) > 10000}>{pending ? t('jobForm.saving') : t('jobForm.save_correction')}</button>
    </form>
  </Modal>
}
