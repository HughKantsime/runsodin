import { useTranslation } from '../../contexts/I18nContext'
import { useMediaRetry } from '../../hooks/useMediaRetry'
import { jobStatusLabel } from '../jobs/jobUtils'
import { useState } from 'react'
import { useInfiniteQuery, useQueryClient } from '@tanstack/react-query'
import { educationClasses, type PortfolioItem } from '../../api/educationClasses'
import { canDo } from '../../permissions'
import { Button, Input, Select, Card } from '../ui'

export default function StudentPortfolio({ audience, assignmentId, assessable = false }: {
  audience: string; assignmentId?: string; assessable?: boolean
}) {
  const { t } = useTranslation()
  const query = useInfiniteQuery({ queryKey: ['class-portfolio', audience, assignmentId],
    queryFn: ({ pageParam }) => educationClasses.portfolio(assignmentId, pageParam), initialPageParam: 0,
    getNextPageParam: page => page.next_offset ?? undefined })
  if (query.isLoading) return <p>{t('edu.loading_portfolio')}</p>
  if (query.isError) return <p role="alert">{t('edu.unable_to_load_portfolio')} <button onClick={() => query.refetch()}>{t('common.retry')}</button></p>
  const items = query.data?.pages.flatMap(p => p.items) || []
  return <section className="space-y-4" aria-label={assignmentId ? t('edu.assignment_submissions') : t('edu.my_portfolio')}>
    {!items.length && <p>{t('edu.no_submissions_yet')}</p>}
    {items.map(item => <PortfolioCard key={`${item.submission_id}:${item.assessment_revision}`} item={item}
      assessable={assessable && canDo('education.classes_assess')} />)}
    {query.hasNextPage && <Button disabled={query.isFetchingNextPage} onClick={() => query.fetchNextPage()}>{t('edu.more_submissions')}</Button>}
  </section>
}
function PortfolioCard({ item, assessable }: { item: PortfolioItem; assessable: boolean }) {
  const { t } = useTranslation()
  const status = item.learning_status
  const labels: Record<string, string> = { submitted: t('edu.submitted'), reviewed: t('edu.reviewed'), needs_revision: t('edu.needs_revision'), complete: t('edu.complete') }
  const assessment = !status ? t('edu.not_assessed') : t.locale === 'en' || !Object.prototype.hasOwnProperty.call(labels, status) ? status : labels[status]
  const [imageMissing, setImageMissing] = useState(false)
  const [playing, setPlaying] = useState<{ id: number; epoch: number } | null>(null)
  const media = useMediaRetry(playing?.id ?? null)
  const [error, setError] = useState('')
  const [pending, setPending] = useState(false)
  const client = useQueryClient()
  return <Card className="space-y-3">
    <div className="flex gap-4">
      {imageMissing ? <span className="text-sm">{t('recent.no_thumb')}</span> : <img src={item.thumbnail_url} alt={t('edu.preview_of', { name: item.item_name })} className="h-24 w-24 object-contain" onError={() => setImageMissing(true)} />}
      <div><h3 className="font-semibold">{item.item_name}</h3><p>{item.class_title || t('edu.unassigned')} {item.term} · {item.assignment_title}</p>
        <p>{t('edu.portfolio_status', { student: item.student_username, print: jobStatusLabel(item.status, t), assessment })}</p></div>
    </div>
    {!assessable && <><p>{t('edu.grade')} {item.grade || t('edu.not_graded')}</p><p className="whitespace-pre-wrap">{item.feedback || t('edu.no_feedback_yet')}</p></>}
    {item.timelapse_ids.map(id => <Button key={id} variant="secondary" onClick={() => {
      if (playing?.id === id && media.failed) return media.retry()
      media.reset()
      setPlaying({ id, epoch: (playing?.epoch ?? 0) + 1 })
    }}>{t('edu.watch', { id })}</Button>)}
    {playing && <div><Button variant="secondary" onClick={() => { media.reset(); setPlaying(null) }}>{t('edu.close_video')}</Button>
      <video key={`${playing.epoch}:${media.reloadKey}`} className="w-full" controls src={`/api/timelapses/${playing.id}/stream`} onError={media.onError} />
      {media.failed && <p role="alert">{media.error || t('edu.timelapse_unavailable_access_and_recording_provenance_are')}</p>}</div>}
    {assessable && item.assignment_id && <form className="space-y-3" onSubmit={async e => {
      e.preventDefault(); if (pending) return
      const data = new FormData(e.currentTarget)
      setPending(true); setError('')
      try { await educationClasses.assess(item.assignment_id!, item, { feedback: String(data.get('feedback') || ''), grade: String(data.get('grade') || ''), learning_status: String(data.get('status')) }); await client.invalidateQueries({ queryKey: ['class-portfolio'] }) }
      catch (err) { setError(err instanceof Error ? err.message : t('edu.unable_to_save_assessment')) }
      finally { setPending(false) }
    }}>
      <label className="block">{t('edu.feedback')}<textarea name="feedback" className="block w-full rounded bg-[var(--brand-input-bg)] p-2" maxLength={10000} defaultValue={item.feedback || ''} /></label>
      <Input name="grade" label={t('edu.grade_label')} maxLength={100} defaultValue={item.grade || ''} />
      <Select name="status" label={t('edu.assessment_status')} defaultValue={item.learning_status || 'submitted'}>
        <option value="submitted">{t('edu.submitted')}</option><option value="reviewed">{t('edu.reviewed')}</option><option value="needs_revision">{t('edu.needs_revision')}</option><option value="complete">{t('edu.complete')}</option>
      </Select>
      {error && <p role="alert">{error} <button type="button" onClick={() => client.invalidateQueries({ queryKey: ['class-portfolio'] })}>{t('edu.reload_assessment')}</button></p>}
      <Button type="submit" disabled={pending}>{pending ? t('common.saving') : t('edu.save_assessment')}</Button>
    </form>}
  </Card>
}
