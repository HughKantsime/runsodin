import { useTranslation } from '../../contexts/I18nContext'
import { useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { useQueryClient } from '@tanstack/react-query'
import { printJobs } from '../../api/jobs'
import type { OutcomeAnswer } from '../../types/job'
import { formatDate } from '../../utils/shared'
import { Button } from '../ui'
import Modal from '../ui/Modal'
import PrintFailureForm, { canCorrectPrint, reasonLabel } from './PrintFailureForm'

type Props = {
  printId: number; allowed?: boolean; answer?: OutcomeAnswer | null
  reason?: string | null; note?: string | null; inline?: boolean; hideUnansweredWhenLocked?: boolean
}

export default function PrintOutcomePrompt(props: Props) {
  return <PrintReview key={props.printId} {...props} />
}

function PrintReview(props: Props) {
  const [warnings, setWarnings] = useState<string[]>([])
  return <>
    {(!props.hideUnansweredWhenLocked || props.answer || props.allowed) && <Prompt key={JSON.stringify([props.answer?.at, props.allowed])}
      {...props} onWarnings={setWarnings} />}
    {warnings.map(warning => <p key={warning} role="status">{warning}</p>)}
  </>
}

function Prompt({ printId, allowed, answer, reason, note, inline, onWarnings }: Props & {
  onWarnings: (warnings: string[]) => void
}) {
  const { t, formatLocale } = useTranslation()
  const client = useQueryClient()
  const editable = allowed && canCorrectPrint()
  const [saved, setSaved] = useState(answer)
  const [savedChoice, setSavedChoice] = useState<string>()
  const savedReason = savedChoice === undefined ? reason : reasonLabel(savedChoice, t)
  const [savedNote, setSavedNote] = useState(note)
  const [changing, setChanging] = useState(false)
  const [open, setOpen] = useState(false)
  const [choice, setChoice] = useState('')
  const [comment, setComment] = useState('')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const sending = useRef(false)
  async function save(target: 'good' | 'reject' | 'none') {
    if (!editable || sending.current || (target === 'reject' && !choice)) return
    sending.current = true
    setPending(true)
    setError('')
    try {
      const result = await printJobs.answerOutcome(printId,
        target === 'reject' ? { answer: target, reason: choice, note: comment } : { answer: target })
      setSaved(result.outcome_answer)
      setSavedChoice(choice)
      setSavedNote(target === 'reject' ? comment : null)
      onWarnings(result.warnings ?? [])
      setChanging(false)
      setOpen(false)
      await client.invalidateQueries()
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : t('outcome.error'))
    } finally {
      sending.current = false
      setPending(false)
    }
  }
  const form = <PrintFailureForm reason={choice} setReason={setChoice} note={comment} setNote={setComment}
    pending={pending} error={error} submitLabel={t('outcome.reject_print')} onSave={() => void save('reject')} onCancel={() => setOpen(false)} />
  return <div className="min-w-0 space-y-2 p-3 break-words text-sm" onClick={event => event.stopPropagation()}>
    <p role="status">{saved?.answer === 'good' ? t('outcome.passed', { by: saved.by, date: formatDate(saved.at, formatLocale) })
      : saved?.answer === 'reject' ? t('outcome.rejected', { reason: savedReason || t('outcome.no_reason') })
      : editable ? t('outcome.ask') : t('outcome.none')}</p>
    {saved?.answer === 'reject' && <><p>{saved.by}, {formatDate(saved.at, formatLocale)}</p>
      {savedNote && <p className="whitespace-pre-wrap">{savedNote}</p>}</>}
    {editable && (saved && !changing ? <Button variant="secondary" className="min-h-11" onClick={() => setChanging(true)}>{t('outcome.change')}</Button>
      : <div className="flex flex-wrap gap-2">
        <Button className="min-h-11" disabled={pending} onClick={() => void save('good')}>{t('outcome.good')}</Button>
        <Button variant="secondary" className="min-h-11" disabled={pending} onClick={() => { setChoice(''); setComment(''); setError(''); setOpen(true) }}>{t('outcome.reject')}</Button>
        {saved && <Button variant="secondary" className="min-h-11" disabled={pending} onClick={() => void save('none')}>{t('outcome.clear')}</Button>}
      </div>)}
    {error && !open && <p role="alert">{error}</p>}
    {editable && open && (inline ? <section aria-label={t('outcome.reject_print')}>{form}</section>
      : createPortal(<Modal closeLabel={t('common.close')} isOpen title={t('outcome.reject_print')} size="md" onClose={() => { if (!sending.current) setOpen(false) }}>
        {form}
      </Modal>, document.body))}
  </div>
}
