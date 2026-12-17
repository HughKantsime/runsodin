import { useTranslation } from '../../contexts/I18nContext'
import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { educationProgramReports as api, type ProgramMark, type InstructorHours } from '../../api/educationProgramReports'
import { educationClasses, type ClassRow } from '../../api/educationClasses'
import { Button, Card, Input, Select } from '../ui'
import ProgramReportForm from './ProgramReportForm'

const today = () => new Date().toISOString().slice(0, 10)
export default function ProgramReporting({ cls, audience }: { cls: ClassRow; audience: string }) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const [error, setError] = useState('')
  const [pending, setPending] = useState(false)
  const records = useQuery({ queryKey: ['program-records', audience, cls.id], queryFn: () => api.records(cls.id) })
  const roster = useQuery({ queryKey: ['class-roster', audience, cls.id], queryFn: () => educationClasses.roster(cls.id) })
  const action = async (work: () => Promise<unknown>) => {
    if (pending) return
    setPending(true); setError('')
    try { await work() }
    catch (err) { setError(err instanceof Error ? err.message : t('edu.unable_to_complete_reporting_action')) }
    finally { setPending(false) }
  }
  const students = roster.data?.items.filter(r => r.role === 'student') || []
  const orphaned = records.data?.marks.filter(mark => !students.some(student => student.user_id === mark.user_id)) || []
  const reload = () => client.invalidateQueries({ queryKey: ['program-records', audience, cls.id] })
  return <Card className="space-y-4">
    <ProgramReportForm cls={cls} />
    {error && <p role="alert">{error}</p>}
    <details><summary>{t('edu.class_reporting_marks_and_instructor_entered_teaching')}</summary>
      <p>{t('edu.marks_apply_to_this_whole_class_term')}</p>
      {records.isLoading && <p>{t('edu.loading_reporting_records')}</p>}
      {(records.isError || roster.isError) && <p role="alert">{t('edu.unable_to_load_class_reporting_records')} <button onClick={() => { records.refetch(); roster.refetch() }}>{t('common.retry')}</button></p>}
      {records.data && roster.data?.items.filter(r => r.role === 'student').map(student => <MarkEditor key={`${student.user_id}:${records.data.marks.find(m => m.user_id === student.user_id)?.revision ?? 0}`}
        row={records.data!.marks.find(m => m.user_id === student.user_id) || { user_id: student.user_id, participant: false, concentrator: false, revision: 0 }}
        name={student.username} pending={pending} save={row => action(async () => { await api.mark(cls.id, row); await reload() })} />)}
      {orphaned.map(row => <MarkEditor key={`${row.user_id}:${row.revision}`} row={row} formerId={row.user_id} pending={pending} save={value => action(async () => { await api.mark(cls.id, value); await reload() })} />)}
      {records.data?.can_approve_hours && <HoursEditor classId={cls.id} audience={audience} pending={pending} instructors={roster.data?.items.filter(r => r.role === 'manager') || []}
        rows={records.data.hours} save={row => action(async () => { await api.hours(cls.id, row); await reload() })} />}
      {!records.data?.can_approve_hours && <p>{t('edu.a_tenant_administrator_records_and_corrects_instructor')}</p>}
      <ul>{records.data?.hours.map(h => <li key={h.id}>{t('edu.hours', { date: h.activity_date, id: h.instructor_id, count: h.hours })}</li>)}</ul>
      <p>{t('edu.the_most_recent_100_hour_records_are')}</p>
    </details>
  </Card>
}
function MarkEditor({ row, name: username, formerId, save, pending }: { row: ProgramMark; name?: string; formerId?: number; save: (r: ProgramMark) => void; pending: boolean }) {
  const { t } = useTranslation()
  const name = username ?? t('edu.former', { id: formerId! })
  const [participant, setParticipant] = useState(row.participant)
  const [concentrator, setConcentrator] = useState(row.concentrator)
  return <form className="flex flex-wrap gap-3 my-3" onSubmit={e => { e.preventDefault(); save({ ...row, participant, concentrator }) }}>
    <span>{name}</span><label><input type="checkbox" checked={participant} onChange={e => { setParticipant(e.target.checked); if (!e.target.checked) setConcentrator(false) }} /> {t('edu.participant', { name })}</label>
    <label><input type="checkbox" checked={concentrator} onChange={e => { setConcentrator(e.target.checked); if (e.target.checked) setParticipant(true) }} /> {t('edu.concentrator', { name })}</label>
    <Button type="submit" disabled={pending}>{t('edu.marks', { name })}</Button>
  </form>
}
function HoursEditor({ classId, audience, rows, instructors, save, pending }: { classId: string; audience: string; rows: InstructorHours[]; instructors: { user_id: number; username: string }[]; save: (r: InstructorHours) => void; pending: boolean }) {
  const { t } = useTranslation()
  const [instructor, setInstructor] = useState('')
  const [day, setDay] = useState(today())
  const [hours, setHours] = useState('')
  const exact = useQuery({ queryKey: ['program-records', audience, classId, day], queryFn: () => api.records(classId, day), enabled: !!day })
  const existing = (exact.data?.hours || rows).find(r => r.instructor_id === Number(instructor) && r.activity_date === day)
  return <form className="grid gap-3 sm:grid-cols-2 my-4" onSubmit={e => { e.preventDefault(); save({ instructor_id: Number(instructor), activity_date: day, hours: Number(hours), revision: existing?.revision ?? 0 }) }}>
    <Select label={t('edu.instructor_for_teaching_hours')} required value={instructor} onChange={e => setInstructor(e.target.value)}><option value="">{t('edu.choose_instructor')}</option>{instructors.map(i => <option key={i.user_id} value={i.user_id}>{i.username}</option>)}</Select>
    <Input label={t('edu.instruction_date')} type="date" required value={day} onChange={e => setDay(e.target.value)} />
    <Input label={t('edu.instructor_entered_teaching_hours')} type="number" min="0" max="24" step="0.25" required value={hours} onChange={e => setHours(e.target.value)} />
    {existing && <p>{t('edu.replace_hours', { count: existing.hours })}</p>}
    <Button type="submit" disabled={pending || !instructor || exact.isLoading || exact.isError}>{t('edu.record_teaching_hours')}</Button>
    {exact.isError && <p role="alert">{t('edu.unable_to_load_the_selected_date')} <button type="button" onClick={() => exact.refetch()}>{t('common.retry')}</button></p>}
  </form>
}
