import { failureReasons } from './jobUtils'
import { useTranslation } from '../../contexts/I18nContext'
import { useState } from 'react'
import { AlertTriangle } from 'lucide-react'
import { Modal } from '../ui'


export default function FailureReasonModal({ jobId, jobName, onSubmit, onClose, existingReason, existingNotes }: { jobId: number; jobName?: string; onSubmit: (jobId: number, reason: string, notes: string) => Promise<void>; onClose: () => void; existingReason?: string; existingNotes?: string }) {
  const { t } = useTranslation()
  const FAILURE_REASONS = failureReasons(t)
  const [reason, setReason] = useState(existingReason || '')
  const [notes, setNotes] = useState(existingNotes || '')
  const [submitting, setSubmitting] = useState(false)

  const handleSubmit = async () => {
    if (!reason) return
    setSubmitting(true)
    try {
      await onSubmit(jobId, reason, notes)
      onClose()
    } catch (err: any) {
      console.error('Failed to save failure reason:', err)
      setSubmitting(false)
    }
  }

  return (
    <Modal isOpen={true} onClose={onClose} title={t('failureReason.print_failure')} size="md" mobileSheet={false}>
      <div className="space-y-4">
        {jobName && (
          <p className="text-sm text-[var(--brand-text-secondary)]">{t('failureReason.job')} <span className="text-[var(--brand-text-primary)]">{jobName}</span></p>
        )}

        <div>
          <label htmlFor="failure-reason" className="block text-sm font-medium text-[var(--brand-text-secondary)] mb-1.5">
            {t('failureReason.failure_reason')} <span className="text-red-400">*</span>
          </label>
          <select
            id="failure-reason"
            value={reason}
            onChange={e => setReason(e.target.value)}
            className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm text-[var(--brand-text-primary)] focus:outline-hidden focus:border-amber-500"
          >
            <option value="">{t('failureReason.select_a_reason')}</option>
            {FAILURE_REASONS.map(r => (
              <option key={r.value} value={r.value}>{r.label}</option>
            ))}
          </select>
        </div>

        <div>
          <label htmlFor="failure-notes" className="block text-sm font-medium text-[var(--brand-text-secondary)] mb-1.5">
            {t('common.notes')} <span className="text-[var(--brand-text-muted)]">{t('failureReason.optional')}</span>
          </label>
          <textarea
            id="failure-notes"
            value={notes}
            onChange={e => setNotes(e.target.value)}
            placeholder={t('failureReason.notes')}
            rows={3}
            className="w-full bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm text-[var(--brand-text-primary)] placeholder-[var(--brand-text-muted)] focus:outline-hidden focus:border-amber-500 resize-none"
          />
        </div>
      </div>

      <div data-modal-footer className="flex items-center justify-end gap-3 pt-4">
        <button
          onClick={onClose}
          className="px-4 py-2 text-sm text-[var(--brand-text-secondary)] hover:text-[var(--brand-text-primary)] rounded-md"
        >
          {t('common.cancel')}
        </button>
        <button
          onClick={handleSubmit}
          disabled={!reason || submitting}
          className="px-4 py-2 text-sm bg-red-600 hover:bg-red-500 disabled:bg-[var(--brand-card-border)] disabled:text-[var(--brand-text-muted)] text-white rounded-md transition-colors"
        >
          {submitting ? t('jobForm.saving') : existingReason ? t('failureReason.update') : t('failureReason.mark_as_failed')}
        </button>
      </div>
    </Modal>
  )
}
