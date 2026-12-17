import { useTranslation } from '../../contexts/I18nContext'
import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { education } from '../../api'
import { educationClasses, type AssignmentRow, type AssignmentBody } from '../../api/educationClasses'
import { Button, Input, Select } from '../ui'

export default function AssignmentForm({ classId, centerId, audience, existing, onSaved, onCancel }: {
  classId: string; centerId: number; audience: string; existing?: AssignmentRow; onSaved: () => void; onCancel: () => void
}) {
  const { t } = useTranslation()
  const [error, setError] = useState('')
  const [pending, setPending] = useState(false)
  const [auto, setAuto] = useState(!!existing?.auto_printer_ids.length)
  const printers = useQuery({ queryKey: ['class-printers', audience, centerId], queryFn: async () => {
    const items = []; let cursor: string | undefined
    do { const page = await education.listCenterPrinters(centerId, cursor); items.push(...page.items); cursor = page.next_cursor || undefined } while (cursor)
    return items.filter(p => p.state === 'active')
  } })
  return <form className="space-y-3 rounded border border-[var(--brand-card-border)] p-4" onSubmit={async e => {
    e.preventDefault(); if (pending) return
    const form = new FormData(e.currentTarget)
    const num = (key: string) => String(form.get(key) || '').trim() ? Number(form.get(key)) : null
    const minutes = (key: string) => num(key) === null ? null : Math.round(num(key)! * 60)
    const due = String(form.get('due') || '')
    const data: AssignmentBody = {
      title: String(form.get('title')), brief: String(form.get('brief') || ''), due_at: due ? new Date(due).toISOString() : null,
      max_print_seconds: minutes('minutes'), max_material_grams: num('grams'), submission_quota: num('quota'),
      allowed_materials: String(form.get('materials') || '').split(',').map(x => x.trim()).filter(Boolean),
      auto_print_seconds: auto ? minutes('autoMinutes') : null, auto_material_grams: auto ? num('autoGrams') : null,
      auto_printer_ids: auto ? form.getAll('printer').map(Number) : [], state: String(form.get('state') || 'active') as 'active' | 'closed',
    }
    setPending(true); setError('')
    try { await educationClasses.save(classId, data, existing); onSaved() }
    catch (err) { setError(err instanceof Error ? err.message : t('edu.unable_to_save_assignment')) }
    finally { setPending(false) }
  }}>
    <h3 className="font-semibold">{existing ? t('edu.edit_assignment') : t('edu.new_assignment')}</h3>
    <Input name="title" label={t('edu.assignment_title')} required maxLength={200} defaultValue={existing?.title} />
    <label className="block">{t('edu.brief')}<textarea name="brief" className="block w-full rounded bg-[var(--brand-input-bg)] p-2" maxLength={10000} defaultValue={existing?.brief} /></label>
    <Input name="due" label={t('edu.due_date_your_local_time')} type="datetime-local" defaultValue={existing?.due_at ? localDate(existing.due_at) : ''} />
    <div className="grid gap-3 sm:grid-cols-3">
      <Input name="minutes" label={t('edu.maximum_minutes_per_print')} type="number" min="0.01" step="any" defaultValue={existing?.max_print_seconds ? existing.max_print_seconds / 60 : ''} />
      <Input name="grams" label={t('edu.maximum_grams_per_print')} type="number" min="0.01" step="any" defaultValue={existing?.max_material_grams ?? ''} />
      <Input name="quota" label={t('edu.submissions_per_student')} type="number" min="1" defaultValue={existing?.submission_quota ?? ''} />
    </div>
    <Input name="materials" label={t('edu.allowed_materials_comma_separated_blank_allows_any')} defaultValue={existing?.allowed_materials.join(', ')} />
    <p className="text-sm">{t('edu.only_submissions_that_reached_approval_count_toward')}</p>
    <Select name="state" label={t('edu.assignment_availability')} defaultValue={existing?.state || 'active'}><option value="active">{t('edu.open')}</option><option value="closed">{t('edu.closed')}</option></Select>
    <label className="flex gap-2"><input type="checkbox" checked={auto} onChange={e => setAuto(e.target.checked)} />{t('edu.auto_approve_eligible_submissions')}</label>
    {auto && <fieldset className="space-y-3"><legend>{t('edu.auto_approval_rules')}</legend>
      <Input name="autoMinutes" label={t('edu.auto_approve_at_most_minutes')} type="number" min="0.01" step="any" required defaultValue={existing?.auto_print_seconds ? existing.auto_print_seconds / 60 : ''} />
      <Input name="autoGrams" label={t('edu.auto_approve_at_most_grams')} type="number" min="0.01" step="any" required defaultValue={existing?.auto_material_grams ?? ''} />
      <p>{t('edu.approved_printers_the_first_selected_printer_by')}</p>
      {printers.isLoading && <p>{t('floor.loading')}</p>}
      {printers.isError && <p role="alert">{t('edu.unable_to_load_authorized_printers')}</p>}
      {printers.data?.map(p => <label className="flex gap-2" key={p.printer_id}><input name="printer" type="checkbox" value={p.printer_id} defaultChecked={existing?.auto_printer_ids.includes(p.printer_id)} />{p.name}</label>)}
      {printers.data?.length === 0 && <p>{t('edu.no_authorized_printers_ask_an_administrator_to')}</p>}
      <p className="text-sm">{t('edu.compatibility_and_current_instructor_access_are_rechecked')}</p>
    </fieldset>}
    {error && <p role="alert">{error} {t('edu.reload_the_assignment_before_retrying_a_revision')}</p>}
    <Button type="submit" disabled={pending || (auto && !printers.data?.length)}>{pending ? t('common.saving') : t('edu.save_assignment')}</Button>
    <Button type="button" variant="secondary" onClick={onCancel}>{t('common.cancel')}</Button>
  </form>
}
function localDate(value: string) { const date = new Date(value); return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16) }
