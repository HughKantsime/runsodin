import { useTranslation } from '../../contexts/I18nContext'
import PageState from '../../components/ui/PageState'
import Table from '../../components/ui/Table'
import { useState, useRef } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { useLicense } from '../../LicenseContext'
import { groups as groupsApi, users as usersApi, auth as authApi } from '../../api'
import { Users, Plus, Edit2, Trash2, Shield, UserCheck, Eye, X, RefreshCw, Search, Upload, FileSpreadsheet, CheckCircle, AlertTriangle, KeyRound } from 'lucide-react'
import clsx from 'clsx'
import toast from 'react-hot-toast'
import type { UserCreateResult } from '../../types'
import ConfirmModal from '../../components/shared/ConfirmModal'
import UpgradeModal from '../../components/shared/UpgradeModal'
import { DialogSurface } from '../../components/ui'

import RestoreSuperadmin from './RestoreSuperadmin'
import { parseServerDate } from '../../utils/shared'

const API_BASE = '/api'

const fetchUsers = async () => {
  const response = await fetch(`${API_BASE}/users`, {
    credentials: 'include',
  })
  if (!response.ok) throw new Error('Failed to fetch users')
  return response.json()
}

function RoleCode({ code }: { code: string }) {
  const { t } = useTranslation()
  const label = code === 'admin' ? t('permissions.admin') : code === 'operator' ? t('permissions.operator') : code === 'viewer' ? t('permissions.viewer') : ''
  return <>{code}{t.locale !== 'en' && label && <> ({label})</>}</>
}

const roleIcons = { admin: Shield, operator: UserCheck, viewer: Eye }
const roleColors = { admin: 'text-red-400 bg-red-900/30', operator: 'text-[var(--brand-primary)] bg-[var(--brand-primary)]/30', viewer: 'text-[var(--brand-text-secondary)] bg-[var(--brand-input-bg)]' }

export function UserModal({ user, groupsList, hasGroups, onClose, onSave }: { user: any; groupsList?: any[]; hasGroups: boolean; onClose: () => void; onSave: (data: any) => void }) {
  const { t } = useTranslation()
  const [formData, setFormData] = useState({
    username: user?.username || '',
    email: user?.email || '',
    password: '',
    role: user?.role || 'operator',
    is_active: user?.is_active ?? true,
    group_id: user?.group_id || '',
    send_welcome_email: false,
  })

  const handleSubmit = (e) => {
    e.preventDefault()
    const data = { ...formData, group_id: formData.group_id ? parseInt(formData.group_id) : null }
    onSave(data)
  }

  return (
    <div className="fixed inset-0 bg-black/50 flex items-end sm:items-center justify-center z-50 p-0 sm:p-4">
      <DialogSurface role="dialog" aria-modal="true" aria-labelledby="admin-user-modal-title" className="bg-[var(--brand-card-bg)] rounded-t-xl sm:rounded border border-[var(--brand-card-border)] w-full max-w-md p-4 sm:p-6 max-h-[90vh] overflow-y-auto max-sm:h-full max-sm:max-h-none max-sm:max-w-none max-sm:rounded-none">
        <div className="flex justify-between items-center mb-4 md:mb-6">
          <h2 id="admin-user-modal-title" className="text-lg md:text-xl font-display font-bold">{user ? t('admin.edit_user') : t('admin.new_user')}</h2>
          <button onClick={onClose} aria-label={user ? t('admin.close_edit_user_dialog') : t('admin.close_new_user_dialog')} className="text-[var(--brand-text-muted)] hover:text-white max-sm:min-h-11 max-sm:min-w-11 max-sm:flex max-sm:items-center max-sm:justify-center"><X size={20} aria-hidden="true" /></button>
        </div>

        <form onSubmit={handleSubmit} className="space-y-4">
          <div>
            <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('login.username')}</label>
            <input type="text" value={formData.username} onChange={(e) => setFormData({ ...formData, username: e.target.value })} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md py-2 px-3 text-sm focus:outline-hidden focus:border-[var(--brand-primary)]" required />
          </div>
          <div>
            <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('notify.email')}</label>
            <input type="email" value={formData.email} onChange={(e) => setFormData({ ...formData, email: e.target.value })} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md py-2 px-3 text-sm focus:outline-hidden focus:border-[var(--brand-primary)]" required />
          </div>
          {!user && formData.email && (
            <div className="flex items-center gap-2">
              <input type="checkbox" id="send_welcome" checked={formData.send_welcome_email} onChange={(e) => setFormData({ ...formData, send_welcome_email: e.target.checked })} className="rounded-md" />
              <label htmlFor="send_welcome" className="text-sm text-[var(--brand-text-secondary)]">{t('admin.send_welcome_email_with_auto_generated_password')}</label>
            </div>
          )}
          {!formData.send_welcome_email && (
          <div>
            <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{user ? t('admin.new_password_leave_blank_to_keep') : t('login.password')}</label>
            <input type="password" value={formData.password} onChange={(e) => setFormData({ ...formData, password: e.target.value })} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md py-2 px-3 text-sm focus:outline-hidden focus:border-[var(--brand-primary)]" required={!user && !formData.send_welcome_email} placeholder={user ? '' : t('admin.min_8_characters')} />
            {!user && <p className="text-xs text-[var(--brand-text-muted)] mt-1">{t('admin.min_8_characters_with_uppercase_lowercase_and')}</p>}
          </div>
          )}
          <div>
            <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('oidcGroup.role')}</label>
            <select value={formData.role} onChange={(e) => setFormData({ ...formData, role: e.target.value })} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md py-2 px-3 text-sm focus:outline-hidden focus:border-[var(--brand-primary)]">
              <option value="viewer">{t('admin.viewer_read_only')}</option>
              <option value="operator">{t('admin.operator_can_schedule')}</option>
              <option value="admin">{t('admin.admin_full_access')}</option>
            </select>
          </div>
          {hasGroups && (
            <div>
              <label className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('group.group')}</label>
              <select value={formData.group_id} onChange={(e) => setFormData({ ...formData, group_id: e.target.value })} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md py-2 px-3 text-sm focus:outline-hidden focus:border-[var(--brand-primary)]">
                <option value="">{t('admin.no_group')}</option>
                {groupsList?.map(g => (
                  <option key={g.id} value={g.id}>{g.name}</option>
                ))}
              </select>
            </div>
          )}
          {user && (
            <div className="flex items-center gap-2">
              <input type="checkbox" id="is_active" checked={formData.is_active} onChange={(e) => setFormData({ ...formData, is_active: e.target.checked })} className="rounded-md" />
              <label htmlFor="is_active" className="text-sm text-[var(--brand-text-secondary)]">{t('admin.active')}</label>
            </div>
          )}
          <div data-modal-footer className="flex gap-3 pt-4 max-sm:sticky max-sm:bottom-0 max-sm:z-10 max-sm:bg-[var(--brand-card-bg)] max-sm:pb-[calc(0.75rem+env(safe-area-inset-bottom))]">
            <button type="button" onClick={onClose} className="flex-1 py-2 border border-[var(--brand-card-border)] rounded-md hover:bg-[var(--brand-input-bg)] transition-colors text-sm">{t('common.cancel')}</button>
            <button type="submit" className="flex-1 py-2 bg-[var(--brand-primary)] hover:bg-[var(--brand-primary)] text-[var(--brand-on-primary)] rounded-md font-medium transition-colors text-sm">{user ? t('filamentForm.save') : t('admin.create_user')}</button>
          </div>
        </form>
      </DialogSurface>
    </div>
  )
}

export function ImportUsersModal({ onClose, onImported }: { onClose: () => void; onImported: () => void }) {
  const { t } = useTranslation()
  const fileRef = useRef(null)
  const [preview, setPreview] = useState(null)
  const [importing, setImporting] = useState(false)
  const [result, setResult] = useState(null)

  const handleFileSelect = (e) => {
    const file = e.target.files?.[0]
    if (!file) return
    setResult(null)
    const reader = new FileReader()
    reader.onload = (ev) => {
      try {
        const text = ev.target.result as string
        const lines = text.split('\n').filter(l => l.trim())
        if (lines.length < 2) {
          setPreview({ error: t('admin.csv_must_have_a_header_row_and') })
          return
        }
        // Parse header
        const header = lines[0].split(',').map(h => h.trim().toLowerCase().replace(/^["']|["']$/g, ''))
        if (!header.includes('username') || !header.includes('email') || !header.includes('password')) {
          setPreview({ error: t('admin.csv_must_have_columns_username_email_password') })
          return
        }
        // Parse rows
        const rows = []
        for (let i = 1; i < lines.length; i++) {
          const vals = lines[i].split(',').map(v => v.trim().replace(/^["']|["']$/g, ''))
          const row: Record<string, string> = {}
          header.forEach((h, idx) => { row[h] = vals[idx] || '' })
          if (row.username) rows.push(row)
        }
        setPreview({ file, rows, header })
      } catch {
        setPreview({ error: t('admin.failed_to_parse_csv_file') })
      }
    }
    reader.readAsText(file)
  }

  const handleImport = async () => {
    if (!preview?.file) return
    setImporting(true)
    try {
      const data = await usersApi.importCsv(preview.file)
      setResult(data)
      if (data.created > 0) onImported()
    } catch (err: any) {
      setResult({ error: err.message })
    } finally {
      setImporting(false)
    }
  }

  return (
    <div className="fixed inset-0 bg-black/50 flex items-end sm:items-center justify-center z-50 p-0 sm:p-4">
      <DialogSurface role="dialog" aria-modal="true" aria-labelledby="admin-import-modal-title" className="bg-[var(--brand-card-bg)] rounded-t-xl sm:rounded border border-[var(--brand-card-border)] w-full max-w-lg p-4 sm:p-6 max-h-[90vh] overflow-y-auto max-sm:h-full max-sm:max-h-none max-sm:max-w-none max-sm:rounded-none">
        <div className="flex justify-between items-center mb-4">
          <h2 id="admin-import-modal-title" className="text-lg font-display font-bold flex items-center gap-2">
            <Upload size={18} className="text-[var(--brand-primary)]" />
            {t('admin.import_users_from_csv')}
          </h2>
          <button onClick={onClose} aria-label={t('admin.close_import_users_dialog')} className="text-[var(--brand-text-muted)] hover:text-white max-sm:min-h-11 max-sm:min-w-11 max-sm:flex max-sm:items-center max-sm:justify-center"><X size={20} aria-hidden="true" /></button>
        </div>

        {/* Instructions */}
        <div className="bg-[var(--brand-input-bg)] rounded-md p-3 mb-4 text-xs text-[var(--brand-text-secondary)]">
          <p className="font-medium text-[var(--brand-text-secondary)] mb-1">{t('admin.csv_format')}</p>
          <code className="block bg-[var(--brand-card-bg)] rounded px-2 py-1 font-mono">username,email,password,role</code>
          <p className="mt-1">{t('admin.role_is_optional_defaults_to_viewer_valid')}</p>
          <p>{t('admin.passwords_must_be_8_chars_with_uppercase')}</p>
        </div>

        {/* File picker */}
        <input ref={fileRef} type="file" accept=".csv" onChange={handleFileSelect} className="hidden" />
        <button
          onClick={() => fileRef.current?.click()}
          className="w-full px-4 py-3 rounded-md border-2 border-dashed border-[var(--brand-card-border)] text-[var(--brand-text-secondary)] hover:border-[var(--brand-primary)] hover:text-[var(--brand-primary)] text-sm transition-colors mb-4"
        >
          <FileSpreadsheet size={16} className="inline mr-2" />
          {preview?.file ? preview.file.name : t('admin.click_to_select_csv_file')}
        </button>

        {/* Parse error */}
        {preview?.error && (
          <div className="p-3 bg-red-900/30 border border-red-700/50 rounded-md text-sm text-red-300 mb-4">
            {preview.error}
          </div>
        )}

        {/* Preview table */}
        {preview?.rows && (
          <div className="mb-4">
            <p className="text-sm text-[var(--brand-text-secondary)] mb-2">{t('admin.count_user_found_count_users_found', { count: preview.rows.length })}</p>
            <div className="max-h-48 overflow-y-auto border border-[var(--brand-card-border)] rounded-md">
              <Table className="w-full text-xs">
                <thead className="bg-[var(--brand-input-bg)] sticky top-0">
                  <tr>
                    <th className="py-1.5 px-2 text-left text-[var(--brand-text-secondary)]">{t('login.username')}</th>
                    <th className="py-1.5 px-2 text-left text-[var(--brand-text-secondary)]">{t('notify.email')}</th>
                    <th className="py-1.5 px-2 text-left text-[var(--brand-text-secondary)]">{t('oidcGroup.role')}</th>
                  </tr>
                </thead>
                <tbody>
                  {preview.rows.map((row, i) => (
                    <tr key={i} className="border-t border-[var(--brand-card-border)]">
                      <td className="py-1.5 px-2 text-[var(--brand-text-primary)]">{row.username}</td>
                      <td className="py-1.5 px-2 text-[var(--brand-text-secondary)]">{row.email}</td>
                      <td className="py-1.5 px-2 text-[var(--brand-text-secondary)]"><RoleCode code={row.role || 'viewer'} /></td>
                    </tr>
                  ))}
                </tbody>
              </Table>
            </div>
          </div>
        )}

        {/* Result */}
        {result && !result.error && (
          <div className="p-3 rounded-md mb-4 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] text-sm space-y-1">
            <div className="flex items-center gap-2 text-green-400">
              <CheckCircle size={14} />
              {t('admin.count_user_created_count_users_created', { count: result.created })}
            </div>
            {result.skipped > 0 && (
              <div className="text-[var(--brand-text-secondary)]">{t('admin.count_skipped_duplicate_usernames', { count: result.skipped })}</div>
            )}
            {result.errors?.length > 0 && (
              <div className="mt-2">
                <p className="text-amber-400 flex items-center gap-1"><AlertTriangle size={12} /> {t('admin.count_error_count_errors', { count: result.errors.length })}</p>
                <ul className="ml-4 mt-1 text-xs text-[var(--brand-text-muted)] space-y-0.5">
                  {result.errors.slice(0, 10).map((err, i) => (
                    <li key={i}>{t('admin.row_row_reason', { row: err.row, reason: err.reason })}</li>
                  ))}
                  {result.errors.length > 10 && <li>{t('admin.and_count_more', { count: result.errors.length - 10 })}</li>}
                </ul>
              </div>
            )}
          </div>
        )}
        {result?.error && (
          <div className="p-3 bg-red-900/30 border border-red-700/50 rounded-md text-sm text-red-300 mb-4">
            {result.error}
          </div>
        )}

        {/* Actions */}
        <div data-modal-footer className="flex gap-3 max-sm:sticky max-sm:bottom-0 max-sm:z-10 max-sm:bg-[var(--brand-card-bg)] max-sm:pb-[calc(0.75rem+env(safe-area-inset-bottom))]">
          <button onClick={onClose} className="flex-1 py-2 border border-[var(--brand-card-border)] rounded-md hover:bg-[var(--brand-input-bg)] transition-colors text-sm">
            {result ? t('common.close') : t('common.cancel')}
          </button>
          {!result && (
            <button
              onClick={handleImport}
              disabled={!preview?.rows || importing}
              className="flex-1 py-2 bg-[var(--brand-primary)] hover:bg-[var(--brand-primary)] text-[var(--brand-on-primary)] rounded-md font-medium transition-colors text-sm disabled:opacity-50 flex items-center justify-center gap-2"
            >
              {importing ? <RefreshCw size={14} className="animate-spin" /> : <Upload size={14} />}
              {importing ? t('spoolImport.importing') : t('admin.import_count_users', { count: preview?.rows?.length || 0 })}
            </button>
          )}
        </div>
      </DialogSurface>
    </div>
  )
}

export default function Admin() {
  const { t, formatLocale } = useTranslation()
  const queryClient = useQueryClient()
  const { data: actor } = useQuery({ queryKey: ['admin-restore-actor'], queryFn: () => authApi.me?.() ?? null })
  const [showModal, setShowModal] = useState(false)
  const [showImportModal, setShowImportModal] = useState(false)
  const [editingUser, setEditingUser] = useState(null)
  const [searchQuery, setSearchQuery] = useState('')
  const [roleFilter, setRoleFilter] = useState('')
  const [deleteTarget, setDeleteTarget] = useState(null)
  const [mfaTarget, setMfaTarget] = useState<any>(null)
  const mfaResetBusy = useRef(false)
  const [showUpgradeModal, setShowUpgradeModal] = useState(false)

  const { data: users, isLoading } = useQuery({ queryKey: ['users'], queryFn: fetchUsers })
  const lic = useLicense()
  const hasGroups = lic.hasFeature('user_groups')
  const atUserLimit = lic.atUserLimit(users?.length || 0)
  const { data: groupsList } = useQuery({ queryKey: ['groups'], queryFn: groupsApi.list, enabled: hasGroups })
  const groupsById = Object.fromEntries((groupsList || []).map(g => [g.id, g]))

  const createUser = useMutation({
    retry: false,
    mutationFn: async (userData) => {
      const response = await fetch(`${API_BASE}/users`, { method: 'POST', credentials: 'include', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(userData) })
      if (!response.ok) {
        const data = await response.json().catch(() => ({}))
        throw new Error(data.detail || t('admin.failed_to_create_user'))
      }
      return response.json()
    },
    onSuccess: (result: UserCreateResult, request: any) => {
      queryClient.invalidateQueries({ queryKey: ['users'] })
      setShowModal(false)
      if (request.send_welcome_email && request.email && result.welcome_email !== 'sent') {
        toast(result.message || t('admin.account_created_but_welcome_email_delivery_was'), { icon: '⚠️', duration: 8000 })
      }
    },
    onError: (err) => {
      queryClient.invalidateQueries({ queryKey: ['users'] })
      toast.error(err.message)
    },
  })

  const updateUser = useMutation({
    mutationFn: async ({ id, ...userData }: { id: number } & Record<string, unknown>) => {
      const response = await fetch(`${API_BASE}/users/${id}`, { method: 'PATCH', credentials: 'include', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(userData) })
      if (!response.ok) {
        const data = await response.json().catch(() => ({}))
        throw new Error(data.detail || t('admin.failed_to_update_user'))
      }
      return response.json()
    },
    onSuccess: () => { queryClient.invalidateQueries({ queryKey: ['users'] }); setShowModal(false); setEditingUser(null) },
    onError: (err) => toast.error(err.message),
  })

  const deleteUser = useMutation({
    mutationFn: async (id) => {
      const response = await fetch(`${API_BASE}/users/${id}`, { method: 'DELETE', credentials: 'include' })
      if (!response.ok) {
        const data = await response.json().catch(() => ({}))
        throw new Error(data.detail || t('admin.failed_to_delete_user'))
      }
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['users'] }),
    onError: (err) => toast.error(t('admin.delete_failed_message', { message: err.message || t('common.unknown_error') })),
  })

  const handleSave = (formData) => { if (editingUser) { updateUser.mutate({ id: editingUser.id, ...formData }) } else { createUser.mutate(formData) } }
  const handleEdit = (user) => { setEditingUser(user); setShowModal(true) }
  const resetMfa = useMutation({
    mutationFn: (userId: number) => authApi.adminDisableMfa(userId),
    retry: false,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['users'] })
      setMfaTarget(null)
      toast.success(t('admin.mfa_disabled_the_user_can_enroll_again'))
    },
    onError: () => {
      queryClient.invalidateQueries({ queryKey: ['users'] })
      setMfaTarget(null)
      toast.error(t('admin.mfa_reset_could_not_be_confirmed_check'))
    },
    onSettled: () => { mfaResetBusy.current = false },
  })

  const handleDelete = (user) => { setDeleteTarget(user) }

  // Filter users by search and role
  const filteredUsers = (users || []).filter(u => {
    if (searchQuery) {
      const q = searchQuery.toLowerCase()
      if (!u.username.toLowerCase().includes(q) && !u.email?.toLowerCase().includes(q)) return false
    }
    if (roleFilter && u.role !== roleFilter) return false
    return true
  })

  return (
    <div className="p-4 md:p-6">
      <div className="flex flex-col sm:flex-row justify-between items-start sm:items-center gap-3 mb-6 md:mb-8">
        <div className="flex items-center gap-3">
          <Users className="text-[var(--brand-primary)]" size={24} />
          <div>
            <h1 className="text-xl md:text-2xl font-display font-bold">{t('nav.admin')}</h1>
            <p className="text-[var(--brand-text-muted)] text-sm mt-1">{t('admin.manage_users_and_permissions')}</p>
          </div>
        </div>
        <div className="flex gap-2">
          <button onClick={() => setShowImportModal(true)} className="flex items-center gap-2 bg-[var(--brand-input-bg)] hover:bg-[var(--brand-input-bg)] px-4 py-2 rounded-md font-medium transition-colors text-sm">
            <Upload size={16} /> {t('admin.import_csv')}
          </button>
          {atUserLimit
            ? <button onClick={() => setShowUpgradeModal(true)} className="flex items-center gap-2 bg-[var(--brand-input-bg)] text-[var(--brand-text-secondary)] hover:text-[var(--brand-text-secondary)] px-4 py-2 rounded-md font-medium text-sm transition-colors" title={t('admin.user_limit_reached_maxusers_upgrade_to_pro', { maxUsers: lic.maxUsers })}>
                <Plus size={16} /> {t('admin.add_user_limit_maxusers', { maxUsers: String(lic.maxUsers) })}
              </button>
            : <button onClick={() => { setEditingUser(null); setShowModal(true) }} className="flex items-center gap-2 bg-[var(--brand-primary)] hover:bg-[var(--brand-primary)] text-[var(--brand-on-primary)] px-4 py-2 rounded-md font-medium transition-colors text-sm">
                <Plus size={16} /> {t('admin.add_user')}
              </button>
          }
        </div>
      </div>

      {/* Search and Filter */}
      <div className="flex flex-col sm:flex-row gap-3 mb-4">
        <div className="relative flex-1">
          <Search size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-[var(--brand-text-muted)]" />
          <input aria-label={t('admin.search_users_by_name_or_email')}
            type="text"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder={t('admin.search_by_name_or_email')}
            className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md py-2 pl-9 pr-3 text-sm focus:outline-hidden focus:border-[var(--brand-primary)]"
          />
        </div>
        <select
          aria-label={t('admin.filter_users_by_role')}
          value={roleFilter}
          onChange={(e) => setRoleFilter(e.target.value)}
          className="bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md py-2 px-3 text-sm focus:outline-hidden focus:border-[var(--brand-primary)]"
        >
          <option value="">{t('admin.all_roles')}</option>
          <option value="admin">{t('permissions.admin')}</option>
          <option value="operator">{t('permissions.operator')}</option>
          <option value="viewer">{t('permissions.viewer')}</option>
        </select>
      </div>

      <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] overflow-hidden">
        <div className="overflow-x-auto" tabIndex={0} aria-label={t('admin.users_table')}>
          <Table className="w-full min-w-[550px]">
            <thead className="bg-[var(--brand-input-bg)]">
              <tr>
                <th className="text-left py-3 px-3 md:px-4 text-[var(--brand-text-secondary)] font-medium text-xs md:text-sm">{t('quota.user')}</th>
                <th className="text-left py-3 px-3 md:px-4 text-[var(--brand-text-secondary)] font-medium text-xs md:text-sm">{t('oidcGroup.role')}</th>
                {hasGroups && <th className="text-left py-3 px-3 md:px-4 text-[var(--brand-text-secondary)] font-medium text-xs md:text-sm hidden md:table-cell">{t('group.group')}</th>}
                <th className="text-left py-3 px-3 md:px-4 text-[var(--brand-text-secondary)] font-medium text-xs md:text-sm">{t('common.status')}</th>
                <th className="text-left py-3 px-3 md:px-4 text-[var(--brand-text-secondary)] font-medium text-xs md:text-sm hidden md:table-cell">{t('admin.last_login')}</th>
                <th className="text-right py-3 px-3 md:px-4 text-[var(--brand-text-secondary)] font-medium text-xs md:text-sm">{t('common.actions')}</th>
              </tr>
            </thead>
            <tbody>
              {isLoading ? (
                <tr><td colSpan={hasGroups ? 7 : 5} className="py-8 text-center text-[var(--brand-text-muted)] text-sm"><PageState kind="loading" className="flex items-center justify-center gap-2"><RefreshCw size={14} className="animate-spin" />{t('common.loading')}</PageState></td></tr>
              ) : filteredUsers.length === 0 ? (
                <tr><td colSpan={hasGroups ? 7 : 5} className="py-8 text-center text-[var(--brand-text-muted)] text-sm">{(searchQuery || roleFilter) ? t('admin.no_users_match_your_filters') : t('admin.no_users_found')}</td></tr>
              ) : (
                filteredUsers.map((user) => {
                  const RoleIcon = roleIcons[user.role] || Eye
                  return (
                    <tr key={user.id} className="border-t border-[var(--brand-card-border)] hover:bg-[var(--brand-input-bg)]/50 transition-colors">
                      <td className="py-3 px-3 md:px-4">
                        <div>
                          <p className="font-medium text-sm">{user.username}</p>
                          <p className="text-xs text-[var(--brand-text-muted)]">{user.email}</p>
                        </div>
                      </td>
                      <td className="py-3 px-3 md:px-4">
                        <span className={clsx('inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-xs', roleColors[user.role])}>
                          <RoleIcon size={12} />
                          <RoleCode code={user.role} />
                        </span>
                      </td>
                      {hasGroups && <td className="py-3 px-3 md:px-4 text-sm text-[var(--brand-text-secondary)] hidden md:table-cell">
                        {user.group_id ? (groupsById[user.group_id]?.name || '—') : <span className="text-[var(--brand-text-muted)]">—</span>}
                      </td>}
                      <td className="py-3 px-3 md:px-4 text-sm">
                        {user.is_active ? <span className="text-green-400">{t('admin.active')}</span> : <span className="text-[var(--brand-text-muted)]">{t('admin.disabled')}</span>}
                      </td>
                      <td className="py-3 px-3 md:px-4 text-[var(--brand-text-muted)] text-sm hidden md:table-cell">
                        {user.last_login ? parseServerDate(user.last_login).toLocaleDateString(formatLocale) : t('serial.never')}
                      </td>
                      <td className="py-3 px-3 md:px-4">
                        <div className="flex justify-end gap-1">
                          {actor?.role === 'admin' && actor.group_id == null && user.role === 'admin' && user.group_id != null && <RestoreSuperadmin user={user} />}
                          <button onClick={() => handleEdit(user)} className="p-1.5 md:p-2 hover:bg-[var(--brand-input-bg)] rounded-md transition-colors" title={t('common.edit')}><Edit2 size={14} /></button>
                          {user.email && <button onClick={async () => {
                            try { await usersApi.resetPasswordEmail(user.id); toast.success(t('admin.password_reset_link_sent_their_password_has')) }
                            catch { toast.error(t('admin.unable_to_send_a_reset_link_check')) }
                          }} className="p-1.5 md:p-2 hover:bg-[var(--brand-input-bg)] rounded-md transition-colors text-[var(--brand-text-secondary)]" title={t('admin.send_password_reset_link')}><KeyRound size={14} /></button>}
                          {user.mfa_enabled && <button
                            aria-label={t('admin.reset_mfa_for_username', { username: user.username })}
                            disabled={resetMfa.isPending}
                            onClick={() => { if (!mfaResetBusy.current) setMfaTarget(user) }}
                            className="p-1.5 md:p-2 hover:bg-[var(--brand-input-bg)] rounded-md transition-colors"
                            title={t('admin.reset_mfa')}><Shield size={14} /></button>}
                          <button onClick={() => handleDelete(user)} className="p-1.5 md:p-2 hover:bg-red-900/50 text-[var(--brand-text-secondary)] hover:text-red-400 rounded-md transition-colors" title={t('common.delete')}><Trash2 size={14} /></button>
                        </div>
                      </td>
                    </tr>
                  )
                })
              )}
            </tbody>
          </Table>
        </div>
      </div>

      {showModal && (
        <UserModal user={editingUser} groupsList={groupsList} hasGroups={hasGroups} onClose={() => { setShowModal(false); setEditingUser(null) }} onSave={handleSave} />
      )}

      {showImportModal && (
        <ImportUsersModal
          onClose={() => setShowImportModal(false)}
          onImported={() => queryClient.invalidateQueries({ queryKey: ['users'] })}
        />
      )}

      <ConfirmModal
        open={!!deleteTarget}
        onConfirm={() => { deleteUser.mutate(deleteTarget.id); setDeleteTarget(null) }}
        onCancel={() => setDeleteTarget(null)}
        title={t('admin.delete_user')}
        message={deleteTarget ? t('admin.delete_user_username_this_cannot_be_undone', { username: deleteTarget.username }) : ''}
        confirmText={t('common.delete')}
      />
      <ConfirmModal
        open={!!mfaTarget}
        pending={resetMfa.isPending}
        title={t('admin.reset_mfa')}
        message={mfaTarget ? t('admin.disable_mfa_for_username_mfa_protection_will', { username: mfaTarget.username }) : ''}
        confirmText={t('admin.disable_mfa')}
        onCancel={() => { if (!mfaResetBusy.current) setMfaTarget(null) }}
        onConfirm={() => {
          if (!mfaTarget || mfaResetBusy.current) return
          mfaResetBusy.current = true
          resetMfa.mutate(mfaTarget.id)
        }}
      />
      <UpgradeModal isOpen={showUpgradeModal} onClose={() => setShowUpgradeModal(false)} resource="users" />
    </div>
  )
}
