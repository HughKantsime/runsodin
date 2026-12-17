import { useTranslation } from '../../contexts/I18nContext'
import { english } from '../../i18n/translate'
import { useId } from 'react'
import { canDo, getCurrentUser } from '../../permissions'
import { Button, Select, Textarea } from '../ui'

const reasons = (t = english) => [
  ['no_filament', t('failure.no_filament')],
  ['filament_supply', t('failure.supply')],
  ['first_layer', t('failure.first')],
  ['came_loose', t('failure.loose')],
  ['under_extrusion', t('failure.clog')],
  ['printer_fault', t('failure.printer')],
  ['power_connection', t('failure.power')],
  ['other', t('failure.misc')],
]

export function canCorrectPrint() {
  const user = getCurrentUser()
  return !!user && (user.role === 'admin' && !user.group_id ||
    ['operator', 'admin'].includes(user.role) && canDo('jobs.edit'))
}

type Props = {
  reason: string; setReason: (value: string) => void
  note: string; setNote: (value: string) => void
  pending: boolean; error: string; submitLabel: string
  onSave: () => void; onCancel: () => void
}

export default function PrintFailureForm({ reason, setReason, note, setNote, pending, error, submitLabel, onSave, onCancel }: Props) {
  const { t } = useTranslation()
  const id = useId()
  return (
    <form className="space-y-4" onSubmit={event => { event.preventDefault(); onSave() }}>
      <Select id={`${id}-reason`} label={t('common.reason')} required value={reason} onChange={event => setReason(event.target.value)} className="min-h-11">
        <option value="">{t('failure.choose')}</option>
        {reasons(t).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </Select>
      <Textarea id={`${id}-note`} label={t('failure.note')} maxLength={1000} value={note} onChange={event => setNote(event.target.value)} className="min-h-11" />
      <p>{t('failure.effect')}</p>
      {error && <p role="alert">{error}</p>}
      <div data-modal-footer className="flex flex-wrap gap-3">
        <Button type="submit" disabled={pending || !reason} className="min-h-11">{pending ? t('common.saving') : submitLabel}</Button>
        <Button type="button" variant="secondary" disabled={pending} onClick={onCancel} className="min-h-11">{t('common.cancel')}</Button>
      </div>
    </form>
  )
}

export function reasonLabel(value: string, t = english) {
  return reasons(t).find(([code]) => code === value)?.[1]
}
