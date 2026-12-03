import { useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { fetchAPI } from '../../api/client'
import PrintFailureForm, { canCorrectPrint } from './PrintFailureForm'
import PrintOutcomePrompt from './PrintOutcomePrompt'
import Modal from '../ui/Modal'
import { Button } from '../ui'
import ExpandableNote from '../ui/ExpandableNote'
import { formatDate } from '../../utils/shared'

import type { FailureCorrection, OutcomeAnswer } from '../../types/job'

type Props = {
  outcomeAnswer?: OutcomeAnswer | null; outcomeAllowed?: boolean
  printId: number; status: string; endedAt?: string | null
  correction?: FailureCorrection | null; onCorrected?: () => void; inline?: boolean
  canCorrect?: boolean; compactNote?: boolean
}
export default function PrintFailureControl(props: Props) {
  if (props.printId && (props.outcomeAnswer || props.status === 'completed' && props.endedAt && props.outcomeAllowed !== undefined)) {
    return <PrintOutcomePrompt hideUnansweredWhenLocked printId={props.printId} answer={props.outcomeAnswer} allowed={props.outcomeAllowed}
      reason={props.correction?.reason_label} note={props.correction?.note} inline={props.inline} />
  }
  if (!props.printId || (!props.correction && (props.status !== 'cancelled' || !props.endedAt))) return null
  return <Control {...props} />
}

function Control({ printId, correction, onCorrected, inline = false, canCorrect = false, compactNote = false }: Props) {
  const client = useQueryClient()
  const [open, setOpen] = useState(false)
  const [reason, setReason] = useState('')
  const [note, setNote] = useState('')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const [warnings, setWarnings] = useState<string[]>([])
  const editable = canCorrect && canCorrectPrint()
  const finish = async () => {
    await client.invalidateQueries()
    setOpen(false); setWarnings([])
    onCorrected?.()
  }
  const save = async (undo: boolean) => {
    if (pending || !canCorrect || !canCorrectPrint()) return
    setPending(true); setError('')
    try {
      const result = await fetchAPI<{ warnings?: string[] }>(`/print-jobs/${printId}/${undo ? 'undo-failure' : 'mark-failed'}`, {
        method: 'POST', ...(undo ? {} : { body: JSON.stringify({ reason, note }) }),
      })
      if (result?.warnings?.length) setWarnings(result.warnings)
      else await finish()
    } catch (failure: any) {
      setError(failure.message || 'The print could not be updated. Try again.')
    } finally { setPending(false) }
  }
  const title = correction ? 'Back to cancelled' : 'Mark as failed'
  const form = warnings.length ? (
    <div className="space-y-4">
      <div role="status"><p>Undo finished. See the preserved records below.</p>{warnings.map(warning => <p key={warning}>{warning}</p>)}</div>
      <Button type="button" className="min-h-11" onClick={() => void finish()}>Done</Button>
    </div>
  ) : correction ? (
    <div className="space-y-4">
      <p>Restore the cancelled outcome where it still belongs to this correction? Later outcomes and new archives will be kept and explained.</p>
      {error && <p role="alert">{error}</p>}
      <div data-modal-footer className="flex flex-wrap gap-3">
        <Button type="button" disabled={pending} onClick={() => void save(true)} className="min-h-11">Confirm back to cancelled</Button>
        <Button type="button" variant="secondary" disabled={pending} onClick={() => setOpen(false)} className="min-h-11">Keep correction</Button>
      </div>
    </div>
  ) : (
    <PrintFailureForm reason={reason} setReason={setReason} note={note} setNote={setNote}
      pending={pending} error={error} submitLabel="Save failure correction" onSave={() => void save(false)}
      onCancel={() => setOpen(false)} />
  )
  return <div className="text-sm font-normal break-words" onClick={event => event.stopPropagation()}>
    {correction && <div>
      <p>Marked as failed by {correction.by} on {formatDate(correction.at)}: {correction.reason_label}</p>
      {correction.note && (compactNote ? <ExpandableNote text={correction.note} /> : <p className="whitespace-pre-wrap">{correction.note}</p>)}
    </div>}
    {editable && <button type="button" className="min-h-11 underline text-[var(--brand-primary)]" disabled={pending}
      onClick={() => setOpen(true)}>{pending ? 'Saving…' : correction ? 'Back to cancelled' : 'Mark as failed'}</button>}
    {error && !open && <p role="alert">{error}</p>}
    {inline ? open && <section aria-label={title}>{form}</section> : (
      <Modal isOpen={open} onClose={() => { if (!pending) { if (warnings.length) void finish(); else setOpen(false) } }} title={title} size="md">
        {form}
      </Modal>
    )}
  </div>
}
