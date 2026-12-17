import { useTranslation } from '../../contexts/I18nContext'
import { useMemo, useState } from 'react'
import { useInfiniteQuery, useQuery, useQueryClient } from '@tanstack/react-query'
import { ClipboardCheck, Clock3, RefreshCw } from 'lucide-react'
import { auth, education } from '../../api'
import type {
  User,
  EducationCostCenter,
  EducationSubmission,
  EducationSubmissionStatus,
} from '../../types'
import { Button, Card, EmptyState, Select, StatusBadge } from '../ui'
import { educationAudience } from './SubmissionUploadModal'
import SubmissionSliceInfo from './SubmissionSliceInfo'
import ReviewDecisionModal from './ReviewDecisionModal'

interface SubmissionQueueProps {
  centers: EducationCostCenter[]
  reviewable: boolean
  reviewOnly?: boolean
  mineOnly?: boolean
  onRevise?: (submission: EducationSubmission) => void
}

export default function SubmissionQueue({ centers, reviewable, reviewOnly = false, mineOnly = false, onRevise }: SubmissionQueueProps) {
  const { t, formatLocale } = useTranslation()
  const STATUS_OPTIONS: Array<{ value: string; label: string }> = [
    { value: '', label: t('edu.all_statuses') },
    { value: 'archived', label: t('library.archived') },
    { value: 'submitted', label: t('edu.awaiting_review') },
    { value: 'pending', label: t('jobs.approved') },
    { value: 'scheduled', label: t('jobs.scheduled') },
    { value: 'printing', label: t('printers.printing') },
    { value: 'completed', label: t('jobs.completed') },
    { value: 'rejected', label: t('jobs.rejected') },
    { value: 'failed', label: t('jobs.failed') },
    { value: 'cancelled', label: t('jobs.cancelled') },
  ]

  const formatDate = (value: string | null) => {
    if (!value) return t('edu.unknown_time')
    const parsed = new Date(value)
    return Number.isNaN(parsed.valueOf()) ? value : parsed.toLocaleString(formatLocale)
  }
  const queryClient = useQueryClient()
  const { data: principal } = useQuery<User | null>({ queryKey: ['auth', 'me'], queryFn: auth.me, enabled: false })
  const audience = educationAudience(principal)
  const ownerId = principal?.id
  const currentPrincipal = () => queryClient.getQueryData<User | null>(['auth', 'me'])
  const [status, setStatus] = useState(reviewOnly ? 'submitted' : '')
  const [archiveError, setArchiveError] = useState('')
  const [centerId, setCenterId] = useState('')
  const [reviewTarget, setReviewTarget] = useState<{ submission: EducationSubmission; audience: string } | null>(null)
  const centerNames = useMemo(
    () => Object.fromEntries(centers.map((center) => [center.id, center.name])),
    [centers],
  )

  const query = useInfiniteQuery({
    queryKey: ['education-submissions', audience, status, centerId, mineOnly],
    queryFn: ({ pageParam }) => education.listSubmissions({
      archived: status === 'archived',
      status: (status === 'archived' ? undefined : status || undefined) as EducationSubmissionStatus | undefined,
      costCenterId: centerId ? Number(centerId) : undefined,
      cursor: pageParam,
      limit: 25,
    }),
    enabled: !!audience,
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page) => page.next_cursor || undefined,
  })

  const submissions = query.data?.pages.flatMap((page) => page.items) || []

  return (
    <div className="space-y-4">
      {archiveError && <p role="alert">{archiveError}</p>}
      <div className="flex flex-col gap-3 sm:flex-row">
        <Select
          aria-label={t('edu.filter_submissions_by_status')}
          value={status}
          onChange={(event) => setStatus(event.target.value)}
          options={reviewOnly ? STATUS_OPTIONS.filter(option => option.value === 'submitted') : STATUS_OPTIONS}
          wrapperClassName="sm:w-52"
        />
        <Select
          aria-label={t('edu.filter_submissions_by_class_or_club')}
          value={centerId}
          onChange={(event) => setCenterId(event.target.value)}
          wrapperClassName="sm:w-64"
        >
          <option value="">{t('edu.all_classes_and_clubs')}</option>
          {centers.map((center) => (
            <option key={center.id} value={center.id}>{center.name}</option>
          ))}
        </Select>
        <Button
          variant="ghost"
          icon={RefreshCw}
          onClick={() => query.refetch()}
          loading={query.isFetching && !query.isFetchingNextPage}
        >
          {t('common.refresh')}
        </Button>
      </div>

      {query.isLoading ? (
        <Card className="flex min-h-48 items-center justify-center text-sm text-[var(--brand-text-secondary)]">
          <RefreshCw size={16} className="mr-2 animate-spin" /> {t('edu.loading_submissions')}
        </Card>
      ) : query.error ? (
        <Card>
          <p role="alert" className="text-sm text-[var(--status-failed)]">{query.error.message}</p>
          <Button className="mt-3" variant="secondary" onClick={() => query.refetch()}>{t('common.try_again')}</Button>
        </Card>
      ) : submissions.length === 0 ? (
        <Card>
          <EmptyState
            icon={mineOnly ? Clock3 : ClipboardCheck}
            title={mineOnly ? t('edu.no_submissions_yet_label') : t('edu.review_queue_is_clear')}
            description={mineOnly
              ? t('edu.your_submitted_prints_and_their_approval_status')
              : t('edu.new_student_submissions_will_appear_here_when')}
          />
        </Card>
      ) : (
        <div className="grid gap-3">
          {submissions.map((submission) => {
            const canRevise = mineOnly && submission.status === 'rejected' && submission.submitted_by === ownerId
              && !!audience && centers.some(center => center.active && center.id === submission.cost_center_id)
            const canReview = !!audience && reviewable && submission.status === 'submitted'
            return (
              <Card key={submission.id} padding="sm" className="border border-[var(--brand-card-border)]">
                <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <h3 className="truncate text-sm font-semibold text-[var(--brand-text-primary)]">
                        {submission.item_name}
                      </h3>
                      <StatusBadge label={t.locale === 'en' ? undefined : STATUS_OPTIONS.find(option => option.value === submission.status)?.label ?? submission.status} status={submission.status} variant="badge" />
                    </div>
                    <p className="mt-1 text-xs text-[var(--brand-text-secondary)]">
                      {centerNames[submission.cost_center_id] || t('edu.center', { id: submission.cost_center_id })}
                      {!mineOnly && ` · ${submission.submitter_username}`}
                      {' · '}{formatDate(submission.created_at)}
                    </p>
                    {reviewable && <SubmissionSliceInfo audience={audience} id={submission.id} revision={submission.lifecycle_revision} />}
                    {submission.rejection_reason && (
                      <p className="mt-2 text-xs text-[var(--status-failed)]">
                        {submission.rejection_reason}
                      </p>
                    )}
                  </div>
                  {canRevise && onRevise && <Button variant="secondary" size="sm" onClick={() => {
                    if (educationAudience(currentPrincipal()) === audience && currentPrincipal()?.id === submission.submitted_by) onRevise(submission)
                  }}>{t('edu.revise_and_resubmit')}</Button>}
                  {reviewable && status !== 'archived' && ['completed', 'failed', 'rejected', 'cancelled'].includes(submission.status) && <Button variant="secondary" size="sm" onClick={async () => {
                    if (educationAudience(currentPrincipal()) !== audience) return
                    try {
                      await education.archiveSubmission(submission.id, { revision: submission.lifecycle_revision, command_id: crypto.randomUUID() })
                      setArchiveError('')
                      await queryClient.invalidateQueries({ queryKey: ['education-submissions'] })
                      await queryClient.invalidateQueries({ queryKey: ['jobs'] })
                    } catch (error) { setArchiveError(error instanceof Error ? error.message : t('edu.archive_failed')) }
                  }}>{t('spools.archive')}</Button>}
                  {canReview && (
                    <Button
                      variant="secondary"
                      size="sm"
                      icon={ClipboardCheck}
                      className="w-full shrink-0 sm:w-auto"
                      onClick={() => { if (educationAudience(currentPrincipal()) === audience) setReviewTarget({ submission, audience }) }}
                    >
                      {t('edu.review')}
                    </Button>
                  )}
                </div>
              </Card>
            )
          })}
        </div>
      )}

      {query.hasNextPage && (
        <div className="flex justify-center">
          <Button
            variant="secondary"
            onClick={() => query.fetchNextPage()}
            loading={query.isFetchingNextPage}
          >
            {t('jobs.more')}
          </Button>
        </div>
      )}

      <ReviewDecisionModal audience={audience} key={audience} submission={reviewTarget?.audience === audience ? reviewTarget.submission : null} onClose={() => setReviewTarget(null)} />
    </div>
  )
}
