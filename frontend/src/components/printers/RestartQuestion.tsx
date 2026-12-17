import { useTranslation } from '../../contexts/I18nContext'
import { useRef, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { printers, type RestartQuestion as Question } from '../../api'
import { Button } from '../ui'

export default function RestartQuestion({ printerId, question, canAnswer, onNotice }: {
  printerId: number; question: Question; canAnswer: boolean; onNotice: (message: string) => void
}) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const submitting = useRef(false)
  const [notice, setNotice] = useState('')
  const mutation = useMutation({
    retry: false,
    mutationFn: (answer: 'same' | 'new') => printers.answerRestartQuestion(printerId, question.id, answer),
    onSuccess: () => onNotice(t('restart.recorded')),
    onError: () => setNotice(t('restart.failed')),
    onSettled: async () => {
      await Promise.all([['dispatch-recovery', printerId], ['alerts'], ['print-jobs'], ['printers'], ['printer', printerId]].map(queryKey => client.invalidateQueries({ queryKey })))
      submitting.current = false
    },
  })
  function answer(value: 'same' | 'new') {
    if (!canAnswer || submitting.current) return
    submitting.current = true
    mutation.mutate(value)
  }
  if (question.state === 'investigation') return <section aria-label={t('restart.inspect')} className="mb-4 min-w-0 space-y-3 rounded border border-[var(--brand-card-border)] p-3 text-sm break-words">
    <h3 className="font-medium">{t('restart.inspect')}</h3>
    <p>{question.message}</p>
    <p>{t('restart.records', { ids: question.candidate_ids?.join(t.locale === 'ja' ? '、' : ', ') ?? '' })}</p>
  </section>
  return <section aria-label={t('restart.confirm')} className="mb-4 min-w-0 space-y-3 rounded border border-[var(--brand-card-border)] p-3 text-sm break-words">
    <h3 className="font-medium">{t('restart.question')}</h3>
    <p>{t('restart.print', { name: question.print_name })}</p>
    <p>{t('restart.live')}</p>
    <p>{t('restart.linked')}</p>
    <p>{t('restart.saved')}</p>
    <div className="flex flex-col gap-2 sm:flex-row sm:flex-wrap">
      <Button className="min-h-[44px] whitespace-normal" disabled={!canAnswer || mutation.isPending} onClick={() => answer('same')}>{t('restart.same')}</Button>
      <Button className="min-h-[44px] whitespace-normal" variant="secondary" disabled={!canAnswer || mutation.isPending} onClick={() => answer('new')}>{t('restart.new')}</Button>
    </div>
    {!canAnswer && <p>{t('restart.admin')}</p>}
    {notice && <p role="status">{notice}</p>}
  </section>
}
