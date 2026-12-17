import { useTranslation } from '../../contexts/I18nContext'
import TrainingPanel from '../../components/education/TrainingPanel'
import PageState from '../../components/ui/PageState'
import { useEffect, useMemo, useState } from 'react'
import { useInfiniteQuery, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  BookOpenCheck,
  BookOpen,
  Building2,
  ClipboardCheck,
  FileUp,
  GraduationCap,
  Printer,
  ShieldCheck,
  UsersRound,
} from 'lucide-react'
import { auth, education, getEducationMode } from '../../api'
import { useOrg } from '../../contexts/OrgContext'
import { useLicense } from '../../LicenseContext'
import type { EducationCapabilities, EducationCostCenter, EducationSubmission, User } from '../../types'
import CostCenterManager from '../../components/education/CostCenterManager'
import ClassesPanel from '../../components/education/ClassesPanel'
import StudentPortfolio from '../../components/education/StudentPortfolio'
import ClassroomManager from '../../components/education/ClassroomManager'
import TermRetention from '../../components/education/TermRetention'
import EducationQueues from '../../components/education/EducationQueues'
import SubmissionQueue from '../../components/education/SubmissionQueue'
import SubmissionUploadModal, { educationAudience } from '../../components/education/SubmissionUploadModal'
import ReadinessPanel from '../../components/education/ReadinessPanel'
import { Button, Card, EmptyState, PageHeader, StatCard, TabBar, Select } from '../../components/ui'

type WorkbenchTab = 'training' | 'overview' | 'submissions' | 'review' | 'jobs' | 'archive' | 'centers' | 'classroom' | 'classes' | 'portfolio' | 'retention'

export default function EducationWorkbench() {
  const { t } = useTranslation()
  const { data: principal } = useQuery<User | null>({ queryKey: ['auth', 'me'], queryFn: auth.me, enabled: false })
  const org = useOrg()
  const platformAdmin = principal?.role === 'admin' && principal?.group_id === null
  const audience = educationAudience(principal)
  const [revision, setRevision] = useState<EducationSubmission | null>(null)
  const queryClient = useQueryClient()
  const license = useLicense()
  const requestedTab = () => (new URLSearchParams(window.location.search).get('tab') || 'overview') as WorkbenchTab
  const [activeTab, setActiveTab] = useState<WorkbenchTab>(requestedTab)
  const changeTab = (tab: WorkbenchTab) => {
    setActiveTab(tab)
    const url = new URL(window.location.href)
    url.searchParams.set('tab', tab)
    window.history.replaceState({}, '', url)
  }
  useEffect(() => {
    const update = () => setActiveTab(requestedTab())
    window.addEventListener('popstate', update)
    return () => window.removeEventListener('popstate', update)
  }, [])
  const [uploadOpen, setUploadOpen] = useState(false)
  const [includeArchived, setIncludeArchived] = useState(false)

  const modeQuery = useQuery({ queryKey: ['education-mode', audience], queryFn: getEducationMode, enabled: !!audience })
  const capabilitiesQuery = useQuery({
    queryKey: ['education-capabilities', audience],
    queryFn: education.capabilities,
    enabled: !!audience,
  })
  const capabilities = capabilitiesQuery.data

  const centersQuery = useInfiniteQuery({
    queryKey: ['education-centers', audience, includeArchived, org.orgId],
    queryFn: ({ pageParam }) => education.listCenters({
      includeArchived,
      orgId: platformAdmin ? org.orgId : undefined,
      cursor: pageParam,
      limit: 100,
    }),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page) => page.next_cursor || undefined,
    enabled: !!audience && (!!capabilities?.education_enabled || (platformAdmin && !!org.orgId)),
  })
  useEffect(() => {
    if (centersQuery.hasNextPage && !centersQuery.isFetchingNextPage) {
      centersQuery.fetchNextPage()
    }
  }, [centersQuery.hasNextPage, centersQuery.isFetchingNextPage])

  const centers = centersQuery.data?.pages.flatMap((page) => page.items) || []
  const activeCenters = centers.filter((center) => center.active)
  const studentCenters = capabilities?.student ? activeCenters.filter((center) => capabilities.student_cost_center_ids.includes(center.id)) : []
  useEffect(() => {
    setUploadOpen(false)
    setRevision(null)
    setActiveTab(requestedTab())
  }, [audience])
  useEffect(() => {
    if (!capabilities?.student || (revision && !studentCenters.some(center => center.id === revision.cost_center_id))) setUploadOpen(false)
  }, [capabilities?.student, revision, studentCenters])
  const openUpload = () => { setRevision(null); setUploadOpen(true) }
  const managedCenters = activeCenters.filter((center) => capabilities?.managed_cost_center_ids.includes(center.id))

  const tabs = useMemo(() => {
    const items: Array<{ key: WorkbenchTab; label: string; icon: typeof GraduationCap }> = [
      { key: 'overview', label: t('edu.overview'), icon: GraduationCap },
    ]
    if (license.hasFeature('classes')) {
      items.push({ key: 'classes', label: t('edu.classes_assignments'), icon: BookOpen })
      items.push({ key: 'portfolio', label: t('edu.my_portfolio'), icon: GraduationCap })
    }
    if (capabilities?.student) items.push({ key: 'submissions', label: t('edu.my_submissions'), icon: FileUp })
    if (capabilities?.manager || capabilities?.tenant_admin) {
      items.push({ key: 'review', label: t('edu.review_queue'), icon: ClipboardCheck })
      items.push({ key: 'jobs', label: t('edu.job_queue'), icon: Printer })
      items.push({ key: 'archive', label: t('edu.archive_tab'), icon: BookOpenCheck })
    }
    if (license.hasFeature('training_signoff')) items.push({ key: 'training', label: t('permissions.training'), icon: GraduationCap })
    if (capabilities?.tenant_admin) items.push({ key: 'centers', label: t('edu.cost_centers_rosters'), icon: Building2 })
    if (capabilities?.tenant_admin) items.push({ key: 'classroom', label: 'Google Classroom', icon: BookOpen })
    if (capabilities?.tenant_admin && license.hasFeature('term_retention')) items.push({ key: 'retention', label: t('edu.term_retention'), icon: ShieldCheck })
    return items
  }, [capabilities, license, t])

  useEffect(() => {
    if (capabilitiesQuery.isLoading || platformAdmin) return
    if (!tabs.some((tab) => tab.key === activeTab)) setActiveTab('overview')
  }, [activeTab, tabs, capabilitiesQuery.isLoading, platformAdmin])

  useEffect(() => {
    if (!capabilities?.tenant_admin || !new URLSearchParams(window.location.search).has('classroom')) return
    setActiveTab('classroom')
    const url = new URL(window.location.href)
    url.searchParams.delete('classroom')
    url.searchParams.set('tab', 'classroom')
    window.history.replaceState({}, '', url)
  }, [capabilities?.tenant_admin])

  if (!audience) return <div className="p-4 md:p-6">{t('edu.sign_in_to_view_education')}</div>

  if (capabilitiesQuery.isLoading || modeQuery.isLoading || license.loading) {
    return <PageState kind="loading" className="p-4 md:p-6 text-sm text-[var(--brand-text-secondary)]">{t('edu.loading_education_workspace')}</PageState>
  }

  if (capabilitiesQuery.isError || modeQuery.isError || license.loadError) {
    return (
      <div className="p-4 md:p-6">
        <PageHeader icon={GraduationCap} title="Education" subtitle={t('edu.classroom_print_review_and_cost_center_access')} />
        <Card><EmptyState icon={ShieldCheck} title={t('edu.unable_to_load_education_access')}
          description={t('edu.reload_this_page_to_try_again_your')} /></Card>
      </div>
    )
  }

  const installationEnabled = license.isEducation && license.hasFeature('education_workflows')
  if (installationEnabled && platformAdmin) {
    return <div className="p-4 md:p-6 space-y-4">
      <PageHeader icon={GraduationCap} title={t('edu.education_administration')} subtitle={t('edu.manage_a_school_without_changing_your_platform')} />
      <Select aria-label={t('edu.school_to_administer')} value={org.orgId ?? ''} onChange={event => org.switchOrg(event.target.value ? Number(event.target.value) : null)}>
        <option value="">{t('edu.select_a_school')}</option>
        {org.orgs.map(school => <option key={school.id} value={school.id}>{school.name}</option>)}
      </Select>
      <p>{t('edu.use_a_school_level_admin_account_for')}</p>
      {org.orgId && modeQuery.data?.enabled && <>
        <CostCenterManager key={org.orgId} orgId={org.orgId} centers={centers} includeArchived={includeArchived} onIncludeArchivedChange={setIncludeArchived} loading={centersQuery.isLoading || centersQuery.isFetchingNextPage} />
        <ReadinessPanel orgId={org.orgId} />
        <TabBar tabs={[{ key: 'review', label: t('edu.review_queue') }, { key: 'jobs', label: t('edu.job_queue') }, { key: 'archive', label: t('edu.archive_tab') }]} activeTab={activeTab} onTabChange={key => changeTab(key as WorkbenchTab)} />
        {(['review', 'jobs', 'archive'] as const).includes(activeTab as 'review' | 'jobs' | 'archive') && <EducationQueues key={`${org.orgId}-${activeTab}`} audience={audience} orgId={org.orgId} readOnly kind={activeTab as 'review' | 'jobs' | 'archive'} />}
      </>}
      {!modeQuery.data?.enabled && <p>{t('edu.enable_education_mode_in_settings_to_configure')}</p>}
    </div>
  }
  if (!installationEnabled || !capabilities?.education_enabled) {
    return (
      <div className="p-4 md:p-6">
        <PageHeader icon={GraduationCap} title="Education" subtitle={t('edu.classroom_print_review_and_cost_center_access')} />
        <Card>
          <EmptyState
            icon={ShieldCheck}
            title={installationEnabled ? t('edu.education_access_unavailable') : t('edu.education_entitlement_required')}
            description={installationEnabled
              ? t('edu.the_server_has_not_enabled_education_access')
              : t('edu.this_installation_does_not_currently_report_an')}
          />
        </Card>
      </div>
    )
  }

  if (!modeQuery.data?.enabled) {
    return (
      <div className="p-4 md:p-6">
        <PageHeader icon={GraduationCap} title="Education" subtitle={t('edu.classroom_print_review_and_cost_center_access')} />
        <Card>
          <EmptyState
            icon={BookOpenCheck}
            title={t('edu.education_mode_is_off')}
            description={capabilities.tenant_admin
              ? t('edu.enable_education_mode_in_settings_to_expose')
              : t('edu.ask_an_administrator_to_enable_education_mode')}
          />
        </Card>
      </div>
    )
  }

  const visibleCenters: EducationCostCenter[] = capabilities.tenant_admin
    ? activeCenters
    : activeCenters.filter((center) => (
        capabilities.student_cost_center_ids.includes(center.id)
        || capabilities.managed_cost_center_ids.includes(center.id)
      ))

  return (
    <div className="p-4 md:p-6">
      <PageHeader
        icon={GraduationCap}
        title="Education"
        subtitle={t('edu.classes_student_submissions_teacher_review_and_authorized')}
      >
        {capabilities.student && studentCenters.length > 0 && (
          <Button icon={FileUp} onClick={openUpload}>{t('edu.submit_print')}</Button>
        )}
      </PageHeader>

      <div className="mb-5 overflow-x-auto pb-1">
        <TabBar
          tabs={tabs}
          activeTab={activeTab}
          onTabChange={(key) => changeTab(key as WorkbenchTab)}
          variant="inline"
        />
      </div>

      {activeTab === 'overview' && (
        <Overview
          capabilities={capabilities}
          activeCenters={activeCenters}
          studentCenters={studentCenters}
          managedCenters={managedCenters}
          onSubmit={openUpload}
          onReview={() => changeTab('review')}
          onManage={() => changeTab('centers')}
        />
      )}

      {activeTab === 'training' && license.hasFeature('training_signoff') && <TrainingPanel key={audience} audience={audience} centers={visibleCenters} />}

      {activeTab === 'submissions' && (
        <SubmissionQueue key={`submissions-${audience}`} centers={studentCenters} reviewable={false} mineOnly onRevise={(submission) => {
          setRevision(submission)
          setUploadOpen(true)
        }} />
      )}

      {activeTab === 'review' && (
        <SubmissionQueue
          key={`review-${audience}`}
          centers={capabilities.tenant_admin ? activeCenters : managedCenters}
          reviewable
          reviewOnly
        />
      )}

      {(activeTab === 'jobs' || activeTab === 'archive') && <EducationQueues key={`${audience}-${activeTab}`} audience={audience} kind={activeTab} />}

      {activeTab === 'centers' && capabilities.tenant_admin && (
        <CostCenterManager
          centers={centers}
          includeArchived={includeArchived}
          onIncludeArchivedChange={setIncludeArchived}
          loading={centersQuery.isLoading || centersQuery.isFetchingNextPage}
        />
      )}

      {activeTab === 'classes' && license.hasFeature('classes') && <ClassesPanel key={audience} audience={audience} managedCenters={capabilities.tenant_admin ? activeCenters : managedCenters} />}
      {activeTab === 'portfolio' && license.hasFeature('classes') && <StudentPortfolio key={audience} audience={audience} />}

      {activeTab === 'retention' && capabilities.tenant_admin && license.hasFeature('term_retention') && <TermRetention key={audience} audience={audience} centers={centers} />}
      {activeTab === 'classroom' && capabilities.tenant_admin && (
        <ClassroomManager centers={centers} />
      )}

      <SubmissionUploadModal
        key={audience}
        audience={audience}
        revision={revision}
        open={uploadOpen}
        onClose={() => setUploadOpen(false)}
        centers={studentCenters}
        onCreated={() => {
          queryClient.invalidateQueries({ queryKey: ['education-submissions'] })
          queryClient.invalidateQueries({ queryKey: ['education-centers'] })
          changeTab('submissions')
        }}
      />
    </div>
  )
}

function Overview({
  capabilities,
  activeCenters,
  studentCenters,
  managedCenters,
  onSubmit,
  onReview,
  onManage,
}: {
  capabilities: EducationCapabilities
  activeCenters: EducationCostCenter[]
  studentCenters: EducationCostCenter[]
  managedCenters: EducationCostCenter[]
  onSubmit: () => void
  onReview: () => void
  onManage: () => void
}) {
  const { t } = useTranslation()
  const activeGrants = activeCenters.reduce((sum, center) => sum + center.counts.active_grants, 0)
  const activePrinters = activeCenters.reduce((sum, center) => sum + center.counts.active_printers, 0)
  return (
    <div className="space-y-5">
      <div className={t.locale === 'en' ? 'grid grid-cols-2 gap-3 lg:grid-cols-4' : 'grid gap-3 sm:grid-cols-2 lg:grid-cols-4'}>
        <StatCard label={t('edu.active_centers')} value={activeCenters.length} icon={Building2} />
        <StatCard label={t('edu.roster_grants')} value={activeGrants} icon={UsersRound} />
        <StatCard label={t('edu.printer_grants')} value={activePrinters} icon={Printer} />
        <StatCard
          label={t('edu.your_access')}
          value={[capabilities.tenant_admin && t('nav.admin'), capabilities.manager && t('roster.manager'), capabilities.student && t('roster.student')].filter(Boolean).join(' + ') || t('edu.no_classroom_access')}
          icon={ShieldCheck}
        />
      </div>

      <p className="text-sm text-[var(--brand-text-secondary)]">
        {t('edu.classroom_access_is_assigned_separately_from_your')}
      </p>
      <div className="grid gap-4 lg:grid-cols-3">
        {capabilities.student && (
          <ActionCard
            icon={FileUp}
            title={t('edu.submit_a_sliced_print')}
            description={t('edu.upload', { count: studentCenters.length })}
            action={t('edu.submit_print')}
            onClick={onSubmit}
            disabled={studentCenters.length === 0}
          />
        )}
        {(capabilities.manager || capabilities.tenant_admin) && (
          <ActionCard
            icon={ClipboardCheck}
            title={t('edu.review_student_work')}
            description={capabilities.tenant_admin
              ? t('edu.review_submissions_across_every_active_cost_center')
              : t('edu.managed', { count: managedCenters.length })}
            action={t('edu.open_review')}
            onClick={onReview}
          />
        )}
        {capabilities.tenant_admin && (
          <ActionCard
            icon={Building2}
            title={t('edu.manage_classes_and_clubs')}
            description={t('edu.assign_students_managers_and_authorized_printers_with')}
            action={t('edu.manage')}
            onClick={onManage}
          />
        )}
      </div>
      {capabilities.tenant_admin && <ReadinessPanel />}
    </div>
  )
}

function ActionCard({
  icon: Icon,
  title,
  description,
  action,
  onClick,
  disabled = false,
}: {
  icon: typeof GraduationCap
  title: string
  description: string
  action: string
  onClick: () => void
  disabled?: boolean
}) {
  return (
    <Card className="flex min-h-48 flex-col border border-[var(--brand-card-border)]">
      <Icon size={20} className="text-[var(--brand-primary)]" />
      <h2 className="mt-4 text-sm font-semibold text-[var(--brand-text-primary)]">{title}</h2>
      <p className="mt-2 flex-1 text-xs leading-relaxed text-[var(--brand-text-secondary)]">{description}</p>
      <Button className="mt-5 w-full" variant="secondary" onClick={onClick} disabled={disabled}>{action}</Button>
    </Card>
  )
}
