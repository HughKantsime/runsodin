import { useTranslation } from '../../contexts/I18nContext'
import { useEffect, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { BookOpen, Link2, Link2Off, RefreshCw, Save, ShieldCheck, UsersRound } from 'lucide-react'
import { classroom } from '../../api'
import type { ClassroomCourse, EducationCostCenter } from '../../types'
import { Button, Card, EmptyState, Input, Modal, Select, Switch } from '../ui'

export default function ClassroomManager({ centers }: { centers: EducationCostCenter[] }) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const [clientId, setClientId] = useState('')
  const [clientSecret, setClientSecret] = useState('')
  const [domains, setDomains] = useState('')
  const [selectedCourse, setSelectedCourse] = useState<ClassroomCourse | null>(null)
  const [targetCenter, setTargetCenter] = useState('new')
  const [updateMetadata, setUpdateMetadata] = useState(false)
  const [disconnectOpen, setDisconnectOpen] = useState(false)
  const [message, setMessage] = useState<{ type: 'success' | 'error'; text: string } | null>(null)

  const statusQuery = useQuery({ queryKey: ['classroom-status'], queryFn: classroom.status })
  const status = statusQuery.data
  useEffect(() => {
    if (!status) return
    setClientId(status.client_id)
    setDomains(status.allowed_domains)
  }, [status])

  const coursesQuery = useQuery({
    queryKey: ['classroom-courses'],
    queryFn: classroom.courses,
    enabled: !!status?.connected,
  })
  const previewQuery = useQuery({
    queryKey: ['classroom-preview', selectedCourse?.id],
    queryFn: () => classroom.preview(selectedCourse!.id),
    enabled: !!status?.connected && !!selectedCourse,
  })
  const preview = previewQuery.data

  useEffect(() => {
    if (preview?.mapping) setTargetCenter(String(preview.mapping.cost_center_id))
    else setTargetCenter('new')
  }, [preview])

  const configure = useMutation({
    mutationFn: () => classroom.configure({
      client_id: clientId.trim(),
      allowed_domains: domains.trim(),
      ...(clientSecret ? { client_secret: clientSecret } : {}),
    }),
    onSuccess: (next) => {
      queryClient.setQueryData(['classroom-status'], next)
      setClientSecret('')
      setMessage({ type: 'success', text: t('edu.google_classroom_oauth_settings_saved') })
    },
    onError: (error) => setMessage({ type: 'error', text: error instanceof Error ? error.message : t('edu.unable_to_save_classroom_settings') }),
  })

  const connect = useMutation({
    mutationFn: classroom.connectUrl,
    onSuccess: ({ authorization_url }) => window.location.assign(authorization_url),
    onError: (error) => setMessage({ type: 'error', text: error instanceof Error ? error.message : t('edu.unable_to_start_google_authorization') }),
  })

  const disconnectMutation = useMutation({
    mutationFn: classroom.disconnect,
    onSuccess: (next) => {
      queryClient.setQueryData(['classroom-status'], next)
      queryClient.removeQueries({ queryKey: ['classroom-courses'] })
      queryClient.removeQueries({ queryKey: ['classroom-preview'] })
      setSelectedCourse(null)
      setDisconnectOpen(false)
      setMessage({ type: 'success', text: t('edu.google_authorization_removed_imported_classes_and_grants') })
    },
    onError: (error) => setMessage({ type: 'error', text: error instanceof Error ? error.message : t('edu.unable_to_disconnect_classroom') }),
  })

  const importMutation = useMutation({
    mutationFn: () => classroom.importCourse(selectedCourse!.id, {
      ...(targetCenter !== 'new' ? { cost_center_id: Number(targetCenter) } : {}),
      update_metadata: updateMetadata,
      command_id: crypto.randomUUID(),
    }),
    onSuccess: (result) => {
      setMessage({
        type: 'success',
        text: t('edu.imported', { teachers: t('edu.teachers', { count: result.teachers }), students: t('edu.students', { count: result.students }) }),
      })
      queryClient.invalidateQueries({ queryKey: ['classroom-preview'] })
      queryClient.invalidateQueries({ queryKey: ['education-centers'] })
    },
    onError: (error) => setMessage({ type: 'error', text: error instanceof Error ? error.message : t('edu.classroom_roster_import_failed') }),
  })

  const activeCenters = useMemo(() => centers.filter((center) => center.active), [centers])
  if (statusQuery.isLoading) return <p className="text-sm text-[var(--brand-text-secondary)]">{t('edu.loading_google_classroom')}</p>
  if (statusQuery.isError) {
    return <EmptyState icon={BookOpen} title={t('edu.classroom_status_unavailable')} description={t('edu.odin_could_not_load_the_tenant_classroom')} />
  }

  return (
    <div className="space-y-5">
      <Card className="border border-[var(--brand-card-border)]">
        <div className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
          <div className="flex items-start gap-3">
            <BookOpen size={20} className="mt-0.5 shrink-0 text-[var(--brand-primary)]" aria-hidden="true" />
            <div>
              <h2 className="text-sm font-semibold text-[var(--brand-text-primary)]">{t('edu.google_classroom_roster_import')}</h2>
              <p className="mt-1 text-xs leading-relaxed text-[var(--brand-text-secondary)]">
                {t('edu.separate_read_only_authorization_for_courses_and')}
              </p>
              {status?.account_email && <p className="mt-2 text-xs text-[var(--brand-text-muted)]">{t('edu.connected', { email: status.account_email })}</p>}
            </div>
          </div>
          <span className={`inline-flex w-fit items-center gap-2 rounded-md border px-2.5 py-1 text-xs ${status?.connected ? 'border-[var(--status-completed)] text-[var(--status-completed)]' : 'border-[var(--brand-card-border)] text-[var(--brand-text-secondary)]'}`}>
            <span className={`h-1.5 w-1.5 rounded-full ${status?.connected ? 'bg-[var(--status-completed)]' : 'bg-[var(--status-pending)]'}`} />
            {status?.connected ? t('setupPrinter.connected') : status?.state === 'reconnect_required' ? t('edu.reconnect_required') : status?.state && status.state !== 'not_connected' ? status.state : t('edu.not_connected')}
          </span>
        </div>
      </Card>

      <Card className="space-y-4 border border-[var(--brand-card-border)]">
        <div>
          <h3 className="text-sm font-semibold text-[var(--brand-text-primary)]">{t('edu.oauth_client')}</h3>
          <p className="mt-1 text-xs text-[var(--brand-text-secondary)]">{t('edu.use_a_google_web_oauth_client_whose')}</p>
        </div>
        <Input label={t('edu.google_oauth_client_id')} value={clientId} onChange={(event) => setClientId(event.target.value)} className="font-mono" />
        <div className="grid gap-4 md:grid-cols-2">
          <Input
            label={status?.configured ? t('edu.client_secret_configured') : t('shopify.client_secret')}
            type="password"
            value={clientSecret}
            onChange={(event) => setClientSecret(event.target.value)}
            placeholder={status?.configured ? t('oidc.leave_blank_to_keep_current_secret') : t('oidc.enter_client_secret')}
            autoComplete="new-password"
            className="font-mono"
          />
          <Input label={t('edu.allowed_workspace_domains')} value={domains} onChange={(event) => setDomains(event.target.value)} placeholder="school.example.org" className="font-mono" />
        </div>
        <div className="flex flex-col gap-3 sm:flex-row sm:justify-end">
          <Button variant="secondary" icon={Save} loading={configure.isPending} disabled={!clientId.trim() || !domains.trim() || (!status?.configured && !clientSecret)} onClick={() => configure.mutate()}>
            {t('edu.save_oauth_settings')}
          </Button>
          {status?.connected ? (
            <Button variant="danger" icon={Link2Off} onClick={() => setDisconnectOpen(true)}>{t('edu.disconnect')}</Button>
          ) : (
            <Button icon={Link2} loading={connect.isPending} disabled={!status?.configured} onClick={() => connect.mutate()}>
              {t('edu.authorize_with_google')}
            </Button>
          )}
        </div>
      </Card>

      {message && (
        <div role={message.type === 'error' ? 'alert' : 'status'} className={`rounded-md border p-3 text-sm ${message.type === 'error' ? 'border-[var(--status-failed)] text-[var(--status-failed)]' : 'border-[var(--status-completed)] text-[var(--status-completed)]'}`}>
          {message.text}
        </div>
      )}

      {status?.connected && (
        <div className="grid gap-4 lg:grid-cols-[minmax(0,0.9fr)_minmax(0,1.4fr)]">
          <Card className="border border-[var(--brand-card-border)]">
            <div className="mb-4 flex items-center justify-between gap-3">
              <div>
                <h3 className="text-sm font-semibold text-[var(--brand-text-primary)]">{t('edu.available_courses')}</h3>
                <p className="mt-1 text-xs text-[var(--brand-text-secondary)]">{t('edu.courses_visible_to_the_connected_google_account')}</p>
              </div>
              <Button variant="ghost" size="icon" icon={RefreshCw} aria-label={t('edu.refresh_classroom_courses')} loading={coursesQuery.isFetching} onClick={() => coursesQuery.refetch()} />
            </div>
            {coursesQuery.isLoading ? (
              <p className="text-xs text-[var(--brand-text-secondary)]">{t('edu.loading_courses')}</p>
            ) : coursesQuery.isError ? (
              <p role="alert" className="text-xs text-[var(--status-failed)]">{t('edu.unable_to_load_courses_reconnect_google_classroom')}</p>
            ) : coursesQuery.data?.items.length ? (
              <div className="space-y-2">
                {coursesQuery.data.items.map((course) => (
                  <button
                    key={course.id}
                    type="button"
                    onClick={() => setSelectedCourse(course)}
                    className={`w-full rounded-md border p-3 text-left transition-colors focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-[var(--brand-primary)] ${selectedCourse?.id === course.id ? 'border-[var(--brand-primary)] bg-[var(--brand-surface)]' : 'border-[var(--brand-card-border)] hover:bg-[var(--brand-surface)]'}`}
                  >
                    <span className="block text-sm font-medium text-[var(--brand-text-primary)]">{course.name}</span>
                    <span className="mt-1 block text-xs text-[var(--brand-text-secondary)]">{course.section || t('edu.no_section')}</span>
                  </button>
                ))}
              </div>
            ) : (
              <EmptyState icon={BookOpen} title={t('edu.no_active_courses')} description={t('edu.the_connected_account_cannot_see_any_active')} />
            )}
          </Card>

          <Card className="border border-[var(--brand-card-border)]">
            {!selectedCourse ? (
              <EmptyState icon={ShieldCheck} title={t('edu.select_a_course')} description={t('edu.preview_the_full_teacher_and_student_roster')} />
            ) : previewQuery.isLoading ? (
              <p className="text-sm text-[var(--brand-text-secondary)]">{t('edu.loading_roster_label', { name: selectedCourse.name })}</p>
            ) : previewQuery.isError || !preview ? (
              <EmptyState icon={UsersRound} title={t('edu.roster_unavailable')} description={t('edu.odin_could_not_load_this_roster_no')} />
            ) : (
              <div className="space-y-5">
                <div>
                  <h3 className="text-sm font-semibold text-[var(--brand-text-primary)]">{preview.course.name}</h3>
                  <p className="mt-1 text-xs text-[var(--brand-text-secondary)]">
                    {t('edu.teachers', { count: preview.teachers.length })} · {t('edu.students', { count: preview.students.length })}
                  </p>
                </div>

                <div className="grid grid-cols-3 gap-2 text-center">
                  <RosterStat label={t('edu.add_change')} value={preview.diff.added_or_changed.length} />
                  <RosterStat label={t('common.remove')} value={preview.diff.removed.length} />
                  <RosterStat label={t('edu.unchanged')} value={preview.diff.unchanged} />
                </div>

                <div className="grid gap-4 md:grid-cols-2">
                  <RosterList title={t('edu.teachers')} members={preview.teachers} />
                  <RosterList title={t('edu.students')} members={preview.students} />
                </div>

                <Select label={t('edu.odin_class_or_club')} value={targetCenter} disabled={!!preview.mapping} onChange={(event) => setTargetCenter(event.target.value)}>
                  <option value="new">{t('edu.create_a_new_cost_center_from_this')}</option>
                  {activeCenters.map((center) => <option key={center.id} value={center.id}>{center.name} ({center.code})</option>)}
                </Select>
                {preview.mapping && <p className="text-xs text-[var(--brand-text-muted)]">{t('edu.mapped', { id: preview.mapping.cost_center_id })}</p>}
                <Switch label={t('edu.update_class_name_and_description')} description={t('edu.roster_sync_never_changes_printer_entitlements')} checked={updateMetadata} onChange={(event) => setUpdateMetadata(event.target.checked)} />
                <Button fullWidth icon={UsersRound} loading={importMutation.isPending} onClick={() => importMutation.mutate()}>
                  {preview.mapping ? t('edu.sync_roster') : t('edu.import_course_and_roster')}
                </Button>
              </div>
            )}
          </Card>
        </div>
      )}

      <Modal isOpen={disconnectOpen} onClose={() => setDisconnectOpen(false)} title={t('edu.disconnect_google_classroom')} size="sm" alert>
        <p className="text-sm leading-relaxed text-[var(--brand-text-secondary)]">{t('edu.odin_will_remove_the_retained_google_authorization')}</p>
        <div className="mt-5 flex justify-end gap-2">
          <Button variant="secondary" onClick={() => setDisconnectOpen(false)}>{t('common.cancel')}</Button>
          <Button variant="danger" loading={disconnectMutation.isPending} onClick={() => disconnectMutation.mutate()}>{t('edu.disconnect')}</Button>
        </div>
      </Modal>
    </div>
  )
}

function RosterStat({ label, value }: { label: string; value: number }) {
  return (
    <div className="rounded-md bg-[var(--brand-surface)] p-2">
      <div className="font-mono text-base font-semibold text-[var(--brand-text-primary)]">{value}</div>
      <div className="text-[11px] text-[var(--brand-text-secondary)]">{label}</div>
    </div>
  )
}

function RosterList({ title, members }: { title: string; members: Array<{ provider_user_id: string; name: string; email: string }> }) {
  const { t } = useTranslation()
  return (
    <div>
      <h4 className="mb-2 text-xs font-semibold uppercase tracking-wide text-[var(--brand-text-secondary)]">{title}</h4>
      <div className="max-h-64 space-y-1 overflow-y-auto rounded-md border border-[var(--brand-card-border)] p-2">
        {members.length ? members.map((member) => (
          <div key={member.provider_user_id} className="rounded-sm px-2 py-1.5 hover:bg-[var(--brand-surface)]">
            <div className="truncate text-xs font-medium text-[var(--brand-text-primary)]">{member.name}</div>
            <div className="truncate text-[11px] text-[var(--brand-text-muted)]">{member.email}</div>
          </div>
        )) : <p className="px-2 py-3 text-xs text-[var(--brand-text-muted)]">{t('edu.no_members')}</p>}
      </div>
    </div>
  )
}
