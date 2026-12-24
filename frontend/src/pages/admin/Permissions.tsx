import { useTranslation } from '../../contexts/I18nContext'
import type { Translate } from '../../i18n/translate'
import PageState from '../../components/ui/PageState'
import Table from '../../components/ui/Table'
import { useState, useEffect } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { Shield, RotateCcw, Save, Check, Eye, UserCog, Crown } from 'lucide-react'
import toast from 'react-hot-toast'
import { refreshPermissions } from '../../permissions'
import ConfirmModal from '../../components/shared/ConfirmModal'
import { PageHeader, Button, Card } from '../../components/ui'

async function fetchPerms(t: Translate) {
  const headers = { 'Content-Type': 'application/json' }
  const res = await fetch('/api/permissions?include_locks=true', { headers, credentials: 'include' })
  if (!res.ok) throw new Error(t('permissions.failed_to_load_permissions'))
  return res.json()
}

async function savePerms(data, t: Translate) {
  const headers = { 'Content-Type': 'application/json' }
  const res = await fetch('/api/permissions', { method: 'PUT', headers, credentials: 'include', body: JSON.stringify(data) })
  if (!res.ok) {
    const err = await res.json().catch(() => ({}))
    throw new Error(err.detail || t('archive.failed_to_save'))
  }
  return res.json()
}

async function resetPerms(t: Translate) {
  const headers = { 'Content-Type': 'application/json' }
  const res = await fetch('/api/permissions/reset', { method: 'POST', headers, credentials: 'include' })
  if (!res.ok) throw new Error(t('permissions.failed_to_reset'))
  return res.json()
}

const ROLES = ['admin', 'operator', 'viewer']

const ROLE_META = {
  admin:    { icon: Crown,   color: 'text-yellow-400', label: 'Admin' },
  operator: { icon: UserCog, color: 'text-blue-400',   label: 'Operator' },
  viewer:   { icon: Eye,     color: 'text-[var(--brand-text-secondary)]',   label: 'Viewer' },
}

// Group pages and actions for cleaner display
// Every key here is enforced by the server (backend/core/rbac_routes.py); the
// contract test test_rbac_matrix_completeness checks this list stays complete.
const PAGE_GROUPS = [
  { label: 'Monitor', pages: ['dashboard', 'printers', 'cameras', 'alerts'] },
  { label: 'Work', pages: ['jobs', 'timeline', 'upload', 'maintenance'] },
  { label: 'Library', pages: ['models', 'spools'] },
  { label: 'Business', pages: ['orders', 'products'] },
  { label: 'Analyze', pages: ['analytics', 'calculator'] },
  { label: 'Education', pages: ['education', 'education_reports'] },
  { label: 'System', pages: ['settings', 'admin', 'branding', 'audit'] },
]

const ACTION_GROUPS = [
  { label: 'Training', actions: ['education.training_read', 'education.training_take', 'education.training_manage'] },
  { label: 'Education', actions: ['education.reorder', 'education.roster_manage', 'education.classes_read', 'education.classes_manage', 'education.classes_submit', 'education.classes_assess'] },
  { label: 'Traceability', actions: ['jobs.traceability', 'jobs.inspect', 'jobs.deliver', 'jobs.inspection_policy', 'jobs.traceability_fields'] },
  { label: 'Users', actions: ['users.restore_superadmin'] },
  { label: 'Sublab operations', actions: ['products.square_manage', 'products.square_send', 'products.square_settle', 'products.recipes', 'products.inspections', 'products.outside_prints', 'products.operations', 'products.materials_manage', 'products.materials_preview', 'products.materials_receive', 'products.finishing', 'products.assortment', 'products.assortment_preview'] },
  { label: 'Jobs', actions: ['jobs.submit', 'jobs.create', 'jobs.edit', 'jobs.cancel', 'jobs.delete', 'jobs.start', 'jobs.complete'] },
  { label: 'Approval', actions: ['jobs.approve', 'jobs.reject', 'jobs.resubmit'] },
  { label: 'Printers', actions: ['printers.answer_restart_question', 'printers.dispatch_recovery', 'printers.power_attest', 'printers.add', 'printers.edit', 'printers.delete', 'printers.slots', 'printers.reorder', 'printers.plug'] },
  { label: 'Models', actions: ['models.plates', 'plate_plans.manage', 'models.create', 'models.edit', 'models.delete'] },
  { label: 'Spools', actions: ['spools.edit', 'spools.delete'] },
  { label: 'Archives', actions: ['archives.settle_filament', 'archives.correct_filament'] },
  { label: 'Orders', actions: ['orders.create', 'orders.edit', 'orders.delete', 'orders.ship', 'orders.shopify_manage'] },
  { label: 'Products', actions: ['products.create', 'products.edit', 'products.delete'] },
  { label: 'Other', actions: ['timeline.move', 'upload.upload', 'upload.schedule', 'upload.delete', 'maintenance.log', 'maintenance.tasks', 'alerts.read', 'settings.edit'] },
]

function groupLabel(name: string, t: Translate) {
  switch (name) {
    case 'Admin': return t('permissions.admin')
    case 'Operator': return t('permissions.operator')
    case 'Viewer': return t('permissions.viewer')
    case 'Monitor': return t('permissions.monitor')
    case 'Work': return t('permissions.work')
    case 'Library': return t('permissions.library')
    case 'Business': return t('permissions.business')
    case 'Analyze': return t('permissions.analyze')
    case 'Education': return t('license.education')
    case 'System': return t('settings.system')
    case 'Training': return t('permissions.training')
    case 'Traceability': return t('permissions.traceability')
    case 'Users': return t('permissions.users')
    case 'Sublab operations': return t('permissions.sublab_operations')
    case 'Jobs': return t('nav.jobs')
    case 'Approval': return t('permissions.approval')
    case 'Printers': return t('nav.printers')
    case 'Models': return t('nav.models')
    case 'Spools': return t('nav.spools')
    case 'Archives': return t('nav.archives')
    case 'Orders': return t('nav.orders')
    case 'Products': return t('nav.products')
    case 'Other': return t('failure.misc')
    default: return name
  }
}

export function formatName(key: string, t: Translate) {
  switch (key) {
    case 'dashboard': return t('nav.dashboard')
    case 'printers': return t('nav.printers')
    case 'cameras': return t('nav.cameras')
    case 'alerts': return t('nav.alerts')
    case 'jobs': return t('nav.jobs')
    case 'timeline': return t('nav.timeline')
    case 'upload': return t('nav.upload')
    case 'maintenance': return t('nav.maintenance')
    case 'models': return t('nav.models')
    case 'spools': return t('nav.spools')
    case 'orders': return t('nav.orders')
    case 'products': return t('nav.products')
    case 'analytics': return t('nav.analytics')
    case 'calculator': return t('nav.calculator')
    case 'education': return t('license.education')
    case 'education_reports': return t('permissions.education_reports')
    case 'settings': return t('nav.settings')
    case 'admin': return t('nav.admin')
    case 'branding': return t('nav.branding')
    case 'audit': return t('permissions.audit')
    case 'education.training_read': return t('permissions.training_read')
    case 'education.training_take': return t('permissions.training_take')
    case 'education.training_manage': return t('permissions.training_manage')
    case 'education.reorder': return t('permissions.reorder')
    case 'education.roster_manage': return t('permissions.roster_manage')
    case 'education.classes_read': return t('permissions.classes_read')
    case 'education.classes_manage': return t('permissions.classes_manage')
    case 'education.classes_submit': return t('permissions.classes_submit')
    case 'education.classes_assess': return t('permissions.classes_assess')
    case 'jobs.traceability': return t('permissions.traceability')
    case 'jobs.inspect': return t('permissions.inspect')
    case 'jobs.deliver': return t('permissions.deliver')
    case 'jobs.traceability_fields': return t('permissions.traceability_fields')
    case 'jobs.inspection_policy': return t('permissions.inspection_policy')
    case 'users.restore_superadmin': return t('permissions.restore_superadmin')
    case 'products.square_manage': return t('permissions.square_manage')
    case 'products.square_send': return t('permissions.square_send')
    case 'products.square_settle': return t('permissions.square_settle')
    case 'products.recipes': return t('permissions.recipes')
    case 'products.inspections': return t('permissions.inspections')
    case 'products.outside_prints': return t('permissions.outside_prints')
    case 'products.operations': return t('permissions.operations')
    case 'products.materials_manage': return t('permissions.materials_manage')
    case 'products.materials_preview': return t('permissions.materials_preview')
    case 'products.materials_receive': return t('permissions.materials_receive')
    case 'products.finishing': return t('permissions.finishing')
    case 'products.assortment': return t('permissions.assortment')
    case 'products.assortment_preview': return t('permissions.assortment_preview')
    case 'jobs.submit': return t('permissions.submit')
    case 'jobs.create': return t('common.create')
    case 'jobs.edit': return t('common.edit')
    case 'jobs.cancel': return t('common.cancel')
    case 'jobs.delete': return t('common.delete')
    case 'jobs.start': return t('permissions.start_job')
    case 'jobs.complete': return t('permissions.complete')
    case 'jobs.approve': return t('permissions.approve')
    case 'jobs.reject': return t('permissions.reject')
    case 'jobs.resubmit': return t('permissions.resubmit')
    case 'printers.answer_restart_question': return t('permissions.answer_restart_question')
    case 'printers.dispatch_recovery': return t('recover.title')
    case 'printers.power_attest': return t('permissions.clear_smart_plug_blocks')
    case 'printers.add': return t('common.add')
    case 'printers.edit': return t('common.edit')
    case 'printers.delete': return t('common.delete')
    case 'printers.slots': return t('permissions.slots')
    case 'printers.reorder': return t('permissions.reorder')
    case 'printers.plug': return t('permissions.plug')
    case 'plate_plans.manage': return t('permissions.plate_plans')
    case 'models.plates': return t('library.plates')
    case 'models.create': return t('common.create')
    case 'models.edit': return t('common.edit')
    case 'models.delete': return t('common.delete')
    case 'spools.edit': return t('common.edit')
    case 'spools.delete': return t('common.delete')
    case 'archives.correct_filament': return t('archive.correct_filament')
    case 'archives.settle_filament': return t('archive.settle_filament')
    case 'orders.create': return t('common.create')
    case 'orders.edit': return t('common.edit')
    case 'orders.delete': return t('common.delete')
    case 'orders.ship': return t('permissions.ship')
    case 'orders.shopify_manage': return t('permissions.manage_shopify_orders_admin_only')
    case 'products.create': return t('common.create')
    case 'products.edit': return t('common.edit')
    case 'products.delete': return t('common.delete')
    case 'timeline.move': return t('planner.move')
    case 'upload.upload': return t('nav.upload')
    case 'upload.schedule': return t('jobs.schedule')
    case 'upload.delete': return t('common.delete')
    case 'maintenance.log': return t('permissions.log')
    case 'maintenance.tasks': return t('permissions.tasks')
    case 'alerts.read': return t('permissions.read')
    case 'settings.edit': return t('common.edit')
    default: {
      const action = key.slice(key.indexOf('.') + 1)
      if (t.locale !== 'en') return action
      const word = action.replace(/_/g, ' ')
      return word.charAt(0).toUpperCase() + word.slice(1)
    }
  }
}

function Toggle({ checked, onChange, disabled, label }: { checked: boolean; onChange: () => void; disabled: boolean; label?: string }) {
  return (
    <button onClick={onChange} disabled={disabled} role="switch" aria-checked={checked} aria-label={label}
      className={`w-9 h-5 rounded-full transition-colors flex items-center px-0.5 ${
        checked ? 'bg-green-500/80' : 'bg-[var(--brand-input-bg)]'
      } ${disabled ? 'opacity-40 cursor-not-allowed' : 'cursor-pointer hover:opacity-90'}`}>
      <div className={`w-4 h-4 rounded-full bg-white shadow transition-transform ${checked ? 'translate-x-4' : 'translate-x-0'}`} />
    </button>
  )
}

function MatrixTable({ title, groups, access, type, onToggle, saving, lockedPages = {} }: { lockedPages?: Record<string, string>; title: string; groups: any[]; access: Record<string, string[]>; type: string; onToggle: (type: string, item: string, role: string, enabled: boolean) => void; saving: boolean }) {
  const { t } = useTranslation()
  return (
    <div>
      <h3 className="text-sm font-medium text-[var(--brand-text-secondary)] uppercase tracking-wider mb-3">{title}</h3>
      {type === 'page' && <p className="mb-3 text-sm">{t('permissions.manage_personal_security_on_the_account_page')}</p>}
      <div className="border border-[var(--brand-card-border)] rounded-md overflow-hidden overflow-x-auto">
        <Table className="w-full text-sm min-w-[400px]">
          <thead>
            <tr className="bg-[var(--brand-card-bg)]">
              <th className="text-left px-4 py-3 text-[var(--brand-text-secondary)] text-xs uppercase w-48">
                {type === 'page' ? t('permissions.page') : t('permissions.action')}
              </th>
              {ROLES.map(role => {
                const meta = ROLE_META[role]
                return (
                  <th key={role} className="text-center px-4 py-3 w-28">
                    <div className="flex items-center justify-center gap-1.5">
                      <meta.icon size={14} className={meta.color} />
                      <span className={`text-xs uppercase ${meta.color}`}>{groupLabel(meta.label, t)}</span>
                    </div>
                  </th>
                )
              })}
            </tr>
          </thead>
          <tbody>
            {groups.map(group => {
              const items = type === 'page' ? group.pages : group.actions
              // Filter to only items that exist in the access map
              const validItems = items.filter(item => access[item] !== undefined)
              if (validItems.length === 0) return null
              return [
                <tr key={`group-${group.label}`} className="bg-[var(--brand-input-bg)]/30">
                  <td colSpan={4} className="px-4 py-1.5 text-xs text-[var(--brand-text-muted)] font-medium uppercase tracking-wider">
                    {groupLabel(group.label, t)}
                  </td>
                </tr>,
                ...validItems.map(item => (
                  <tr key={item} className="border-t border-[var(--brand-card-border)]/50 hover:bg-[var(--brand-input-bg)]/20">
                    <td className="px-4 py-2.5 text-[var(--brand-text-primary)]">
                      {type === 'page' ? formatName(item, t) : (
                        <span>
                          <span className="text-[var(--brand-text-muted)]">{item.split('.')[0]}.</span>
                          {formatName(item, t)}
                        </span>
                      )}
                      {lockedPages[item] && <p className="text-xs text-[var(--brand-text-muted)]">{lockedPages[item]}</p>}
                    </td>
                    {ROLES.map(role => {
                      const isChecked = (access[item] || []).includes(role)
                      return (
                        <td key={role} className="text-center px-4 py-2.5">
                          <div className="flex justify-center">
                            <Toggle
                              checked={isChecked}
                              disabled={saving || !!lockedPages[item] || (item === 'printers.power_attest' && role !== 'admin')}
                              label={t.locale === 'en' ? `${role}: ${item}` : t('permissions.role_permission_rolecode_item', { role: groupLabel(ROLE_META[role].label, t), permission: formatName(item, t), roleCode: role, item })}
                              onChange={() => onToggle(type, item, role, !isChecked)}
                            />
                          </div>
                        </td>
                      )
                    })}
                  </tr>
                ))
              ]
            })}
          </tbody>
        </Table>
      </div>
    </div>
  )
}

export default function Permissions() {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const [localPageAccess, setLocalPageAccess] = useState<Record<string, string[]> | null>(null)
  const [localActionAccess, setLocalActionAccess] = useState<Record<string, string[]> | null>(null)
  const [dirty, setDirty] = useState(false)
  const [saveMsg, setSaveMsg] = useState('')
  const [showResetConfirm, setShowResetConfirm] = useState(false)

  const { data, isLoading } = useQuery({
    queryKey: ['permissions'],
    queryFn: () => fetchPerms(t),
  })

  useEffect(() => {
    if (data) {
      setLocalPageAccess(data.page_access)
      setLocalActionAccess(data.action_access)
      setDirty(false)
    }
  }, [data])

  const saveMutation = useMutation({
    mutationFn: (data: any) => savePerms(data, t),
    onSuccess: async (result) => {
      queryClient.setQueryData(['permissions'], { ...result, locked_pages: data.locked_pages })
      queryClient.invalidateQueries({ queryKey: ['permissions'] })
      await refreshPermissions()
      setSaveMsg(t('heatAlert.saved'))
      setDirty(false)
      setTimeout(() => setSaveMsg(''), 2000)
    },
    onError: (err: any) => toast.error(t('permissions.save_permissions_failed_message', { message: err?.message || t('common.unknown_error') })),
  })

  const resetMutation = useMutation({
    mutationFn: () => resetPerms(t),
    onSuccess: async (result) => {
      setLocalPageAccess(result.page_access)
      setLocalActionAccess(result.action_access)
      queryClient.invalidateQueries({ queryKey: ['permissions'] })
      await refreshPermissions()
      setSaveMsg(t('permissions.reset_to_defaults'))
      setDirty(false)
      setTimeout(() => setSaveMsg(''), 2000)
    },
    onError: (err: any) => toast.error(t('permissions.reset_permissions_failed_message', { message: err?.message || t('common.unknown_error') })),
  })

  const handleToggle = (type, item, role, enabled) => {
    if (type === 'page') {
      setLocalPageAccess(prev => {
        const current = [...(prev[item] || [])]
        const next = enabled ? [...current, role] : current.filter(r => r !== role)
        return { ...prev, [item]: next }
      })
    } else {
      setLocalActionAccess(prev => {
        const current = [...(prev[item] || [])]
        const next = enabled ? [...current, role] : current.filter(r => r !== role)
        return { ...prev, [item]: next }
      })
    }
    setDirty(true)
    setSaveMsg('')
  }

  const handleSave = () => {
    saveMutation.mutate({
      page_access: localPageAccess,
      action_access: localActionAccess,
    })
  }

  const handleReset = () => {
    setShowResetConfirm(true)
  }

  if (isLoading || !localPageAccess) {
    return <PageState kind="loading" className="text-[var(--brand-text-muted)] text-center py-12">{t('permissions.loading_permissions')}</PageState>
  }

  const saving = saveMutation.isPending || resetMutation.isPending

  return (
    <div className={t.locale === 'en' ? 'p-4 md:p-6 space-y-6' : 'p-4 md:p-6 space-y-6 min-w-0 [overflow-wrap:anywhere]'}>
      {/* Header */}
      <PageHeader icon={Shield} title={t('nav.permissions')}>
        {saveMsg && (
          <span className="text-green-400 text-sm flex items-center gap-1">
            <Check size={14} /> {saveMsg}
          </span>
        )}
        <Button variant="secondary" size="md" icon={RotateCcw} onClick={handleReset} disabled={saving}>
          {t('permissions.reset_defaults')}
        </Button>
        <Button variant="primary" size="md" icon={Save} onClick={handleSave} disabled={!dirty} loading={saving}>
          {saving ? t('jobForm.saving') : t('filamentForm.save')}
        </Button>
      </PageHeader>

      {/* Role summary */}
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
        {ROLES.map(role => {
          const meta = ROLE_META[role]
          const pageCount = Object.values(localPageAccess).filter(roles => roles.includes(role)).length
          const actionCount = Object.values(localActionAccess).filter(roles => roles.includes(role)).length
          return (
            <Card key={role} padding="md">
              <div className="flex items-center gap-2 mb-2">
                <meta.icon size={18} className={meta.color} />
                <span className={`font-medium ${meta.color}`}>{groupLabel(meta.label, t)}</span>
              </div>
              <div className="text-xs text-[var(--brand-text-secondary)]">
                {t('permissions.count_page_count_pages', { count: pageCount })} · {t('permissions.count_action_count_actions', { count: actionCount })}
              </div>
            </Card>
          )
        })}
      </div>

      {/* Unsaved indicator */}
      {dirty && (
        <div className="bg-yellow-500/10 border border-yellow-500/30 rounded-md px-4 py-2 text-sm text-yellow-400 flex items-center gap-2">
          <div className="w-2 h-2 rounded-full bg-yellow-400 animate-pulse" />
          {t('permissions.unsaved_changes_click_save_to_apply')}
        </div>
      )}

      {/* Page Access Matrix */}
      <div className="overflow-x-auto">
        <MatrixTable
          title={t('permissions.page_access')}
          lockedPages={data?.locked_pages}
          groups={PAGE_GROUPS}
          access={localPageAccess}
          type="page"
          onToggle={handleToggle}
          saving={saving}
        />
      </div>

      {/* Action Access Matrix */}
      <div className="overflow-x-auto">
        <MatrixTable
          title={t('permissions.action_permissions')}
          groups={ACTION_GROUPS}
          access={localActionAccess}
          type="action"
          onToggle={handleToggle}
          saving={saving}
        />
      </div>

      {saveMutation.isError && (
        <div className="bg-red-500/10 border border-red-500/30 rounded-md px-4 py-3 text-sm text-red-400">
          {t('permissions.error_message', { message: saveMutation.error?.message || t('permissions.failed_to_save_permissions') })}
        </div>
      )}

      <ConfirmModal
        open={showResetConfirm}
        onConfirm={() => { setShowResetConfirm(false); resetMutation.mutate() }}
        onCancel={() => setShowResetConfirm(false)}
        title={t('permissions.reset_permissions')}
        message={t('permissions.reset_all_permissions_to_factory_defaults_this')}
        confirmText={t('permissions.reset_to_defaults_2')}
      />
    </div>
  )
}
