import { useTranslation } from '../../contexts/I18nContext'
import { useState } from 'react'
import { Button, Input, Select } from '../ui'
import type { TrainingDefinition, TrainingPrinter } from '../../api/educationTraining'

const empty: TrainingDefinition = { name: '', description: '', scope_kind: 'printer_group', scope_value: '', quiz: [], pass_mark: 80, instructor_required: true, expiry_days: null, active: true }
export default function TrainingEditor({ initial, pending, onSave, onCancel, printers = [], schoolPrinters = [], canManageSchoolWide = false }: {
  canManageSchoolWide?: boolean; printers?: TrainingPrinter[]; schoolPrinters?: TrainingPrinter[];
  initial?: TrainingDefinition; pending: boolean; onSave: (value: TrainingDefinition) => void; onCancel: () => void
}) {
  const { t } = useTranslation()
  const [form, setForm] = useState<TrainingDefinition>(() => initial ? {
    school_wide: initial.school_wide ?? false, name: initial.name, description: initial.description, scope_kind: initial.scope_kind, scope_value: initial.scope_value,
    quiz: initial.quiz, pass_mark: initial.pass_mark, instructor_required: initial.instructor_required, expiry_days: initial.expiry_days, active: initial.active,
  } : empty)
  const update = (patch: Partial<TrainingDefinition>) => setForm({ ...form, ...patch })
  const question = (index: number, patch: Partial<TrainingDefinition['quiz'][number]>) => update({ quiz: form.quiz.map((q, i) => i === index ? { ...q, ...patch } : q) })
  const requirementChanged = initial && (['scope_kind', 'scope_value', 'pass_mark', 'instructor_required'] as const).some(key => form[key] !== initial[key]) ||
    !!initial && (JSON.stringify(form.quiz) !== JSON.stringify(initial.quiz) || !!form.school_wide !== !!initial.school_wide)
  const matched = (form.school_wide ? schoolPrinters : printers).filter(p => form.scope_kind === 'printer_group' ||
    (p[form.scope_kind] ?? '').trim().toLowerCase() === form.scope_value.trim().toLowerCase())
  return <form className="space-y-3" onSubmit={event => { event.preventDefault(); onSave(form) }}>
    <label className="block">{t('edu.training_name')}<Input required maxLength={160} value={form.name} onChange={e => update({ name: e.target.value })} /></label>
    <label className="block">{t('product.description')}<textarea className="w-full bg-[var(--brand-card-bg)] border rounded p-2" maxLength={4000} value={form.description} onChange={e => update({ description: e.target.value })} /></label>
    {canManageSchoolWide && <label className="block"><input type="checkbox" checked={!!form.school_wide} onChange={e => update({ school_wide: e.target.checked })} /> {t('edu.school_wide_training')}</label>}
    <label className="block">{t('edu.printer_scope')}<Select value={form.scope_kind} onChange={e => update({ scope_kind: e.target.value as TrainingDefinition['scope_kind'], scope_value: '' })}>
      <option value="printer_group">{form.school_wide ? t('edu.all_school_printers') : t('edu.all_printers_authorized_for_this_class')}</option><option value="machine_type">{t('edu.machine_type')}</option><option value="model">{t('library.printer_model')}</option>
    </Select></label>
    {form.scope_kind !== 'printer_group' && <label className="block">{form.scope_kind === 'machine_type' ? t('edu.exact_type') : t('edu.exact_model')}<Input required maxLength={160} value={form.scope_value} onChange={e => update({ scope_value: e.target.value })} /></label>}
    <p>{t('edu.matched_printers')} {matched.map(p => p.name).join(', ') || t('edu.none_choose_a_scope_that_matches_an')}</p>
    <label className="block"><input type="checkbox" checked={form.instructor_required} onChange={e => update({ instructor_required: e.target.checked })} /> {t('edu.require_instructor_sign_off')}</label>
    <label className="block">{t('edu.expires_after_days_blank_means_no_expiry')}<Input type="number" min={1} max={3650} value={form.expiry_days ?? ''} onChange={e => update({ expiry_days: e.target.value ? Number(e.target.value) : null })} /></label>
    {form.quiz.map((q, index) => <fieldset className="border rounded p-3 space-y-2" key={index}>
      <legend>{t('edu.question', { number: index + 1 })}</legend>
      <label className="block">{t('edu.question_text')}<Input required maxLength={500} value={q.prompt} onChange={e => question(index, { prompt: e.target.value })} /></label>
      {q.choices.map((choice, ci) => <label className="block" key={ci}>{t('edu.choice', { number: ci + 1 })}<Input required maxLength={300} value={choice} onChange={e => question(index, { choices: q.choices.map((old, i) => i === ci ? e.target.value : old) })} /></label>)}
      <label className="block">{t('edu.correct_choice')}<Select value={q.correct ?? 0} onChange={e => question(index, { correct: Number(e.target.value) })}>{q.choices.map((_, ci) => <option key={ci} value={ci}>{ci + 1}</option>)}</Select></label>
      <Button type="button" variant="secondary" disabled={q.choices.length >= 8} onClick={() => question(index, { choices: [...q.choices, ''] })}>{t('edu.add_choice')}</Button>
      <Button type="button" variant="secondary" onClick={() => update({ quiz: form.quiz.filter((_, i) => i !== index) })}>{t('edu.remove_question')}</Button>
    </fieldset>)}
    <Button type="button" variant="secondary" disabled={form.quiz.length >= 30} onClick={() => update({ quiz: [...form.quiz, { prompt: '', choices: ['', ''], correct: 0 }] })}>{t('edu.add_quiz_question')}</Button>
    {form.quiz.length > 0 && <label className="block">{t('edu.pass_mark')}<Input type="number" min={1} max={100} required value={form.pass_mark} onChange={e => update({ pass_mark: Number(e.target.value) })} /></label>}
    {requirementChanged && <p role="alert">{t('edu.saving_these_requirement_changes_invalidates_existing_completions')}</p>}
    {!form.instructor_required && !form.quiz.length && <p role="alert">{t('edu.add_a_quiz_or_require_instructor_sign')}</p>}
    <div className="flex gap-2"><Button type="submit" disabled={pending || !matched.length || (!form.instructor_required && !form.quiz.length)}>{t('edu.save_training')}</Button><Button type="button" variant="secondary" onClick={onCancel}>{t('common.cancel')}</Button></div>
  </form>
}
