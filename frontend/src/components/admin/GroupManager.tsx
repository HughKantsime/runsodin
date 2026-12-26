import { useTranslation } from '../../contexts/I18nContext'
import PageState from '../ui/PageState'
import Table from '../ui/Table'
import { useId, useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import { useLicense } from '../../LicenseContext'
import type { GroupCreate, GroupUpdate } from '../../types'
import { groups, users as usersApi } from '../../api'
import { Plus, Edit2, Trash2, Users, X, FolderOpen, RefreshCw } from 'lucide-react'

export function GroupModal({ group, operatorAdmins, onClose, onSave }) {
  const { t } = useTranslation()
  const fieldId = useId()
  const [formData, setFormData] = useState({
    name: group?.name || '',
    description: group?.description || '',
    owner_id: group?.owner_id || '',
  })

  const handleSubmit = (e) => {
    e.preventDefault()
    const owner = formData.owner_id ? Number(formData.owner_id) : null
    const { name, description } = formData
    onSave(group && owner === group.owner_id ? { name, description } : { name, description, owner_id: owner })
  }

  return (
    <div className="fixed inset-0 bg-black/50 flex items-end sm:items-center justify-center z-50 p-0 sm:p-4" role="dialog" aria-modal="true" aria-labelledby="group-modal-title">
      <div className="bg-[var(--brand-card-bg)] rounded-t-xl sm:rounded border border-[var(--brand-card-border)] w-full max-w-md p-4 sm:p-6 max-h-[90vh] overflow-y-auto max-sm:h-full max-sm:max-h-none max-sm:max-w-none max-sm:rounded-none">
        <div className="flex justify-between items-center mb-4 md:mb-6">
          <h2 id="group-modal-title" className="text-lg md:text-xl font-display font-bold">{group ? t('group.edit_group') : t('group.new_group')}</h2>
          <button onClick={onClose} className="text-[var(--brand-text-muted)] hover:text-white max-sm:min-h-11 max-sm:min-w-11 max-sm:flex max-sm:items-center max-sm:justify-center" aria-label={t('common.close')}><X size={20} /></button>
        </div>

        <form onSubmit={handleSubmit} className="space-y-4">
          <div>
            <label htmlFor={`${fieldId}-name`} className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('common.name')}</label>
            <input id={`${fieldId}-name`} type="text" value={formData.name} onChange={(e) => setFormData({ ...formData, name: e.target.value })} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md py-2 px-3 text-sm focus:outline-hidden focus:border-[var(--brand-primary)]" required placeholder={t('group.e_g_mrs_smith_s_class')} />
          </div>
          <div>
            <label htmlFor={`${fieldId}-description`} className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('group.description_optional')}</label>
            <textarea id={`${fieldId}-description`} value={formData.description} onChange={(e) => setFormData({ ...formData, description: e.target.value })} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md py-2 px-3 text-sm focus:outline-hidden focus:border-[var(--brand-primary)] resize-none" rows={2} placeholder={t('group.e_g_period_3_engineering')} />
          </div>
          <div>
            <label htmlFor={`${fieldId}-owner`} className="block text-sm text-[var(--brand-text-secondary)] mb-1">{t('group.owner_approver')}</label>
            <select id={`${fieldId}-owner`} value={formData.owner_id} onChange={(e) => setFormData({ ...formData, owner_id: e.target.value })} className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md py-2 px-3 text-sm focus:outline-hidden focus:border-[var(--brand-primary)]">
              <option value="">{t('group.no_owner')}</option>
              {group?.owner_id && !operatorAdmins?.some(u => u.id === group.owner_id) && (
                <option value={group.owner_id} disabled>{group.owner_username || t('group.current_owner')}</option>
              )}
              {operatorAdmins?.map(u => (
                <option key={u.id} value={u.id}>{u.username} ({u.role})</option>
              ))}
            </select>
            <p className="text-xs text-[var(--brand-text-muted)] mt-1">{t('group.the_owner_receives_approval_requests_from_group')}</p>
          </div>
          <div data-modal-footer className="flex gap-3 pt-4 max-sm:sticky max-sm:bottom-0 max-sm:z-10 max-sm:bg-[var(--brand-card-bg)] max-sm:pb-[calc(0.75rem+env(safe-area-inset-bottom))]">
            <button type="button" onClick={onClose} className="flex-1 py-2 border border-[var(--brand-card-border)] rounded-md hover:bg-[var(--brand-input-bg)] transition-colors text-sm">{t('common.cancel')}</button>
            <button type="submit" className="flex-1 py-2 bg-[var(--brand-primary)] hover:bg-[var(--brand-primary)] text-[var(--brand-on-primary)] rounded-md font-medium transition-colors text-sm">{group ? t('filamentForm.save') : t('group.create_group')}</button>
          </div>
        </form>
      </div>
    </div>
  )
}

export default function GroupManager() {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const lic = useLicense()
  const hasUserGroups = lic.hasFeature('user_groups')
  const [showModal, setShowModal] = useState(false)
  const [editingGroup, setEditingGroup] = useState(null)

  const { data: groupsList, isLoading } = useQuery({
    queryKey: ['groups'],
    queryFn: groups.list,
    enabled: hasUserGroups,
  })
  const { data: usersList } = useQuery({
    queryKey: ['users'],
    queryFn: usersApi.list,
    enabled: hasUserGroups,
  })

  const operatorAdmins = usersList?.filter(u => u.is_active && (u.role === 'operator' || u.role === 'admin')) || []

  const mutErr = (label) => (err) => toast.error(`${label}: ${err?.message || t('common.unknown_error')}`)

  const createGroup = useMutation({
    mutationFn: (data: GroupCreate) => groups.create(data),
    onSuccess: () => { queryClient.invalidateQueries({ queryKey: ['groups'] }); setShowModal(false) },
    onError: mutErr(t('group.create_group_failed')),
  })

  const updateGroup = useMutation({
    mutationFn: ({ id, ...data }: { id: number } & GroupUpdate) => groups.update(id, data),
    onSuccess: () => { queryClient.invalidateQueries({ queryKey: ['groups'] }); setShowModal(false); setEditingGroup(null) },
    onError: mutErr(t('group.update_group_failed')),
  })

  const deleteGroup = useMutation({
    mutationFn: (id: number) => groups.delete(id),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['groups'] }),
    onError: mutErr(t('group.delete_group_failed')),
  })

  if (!hasUserGroups) return null

  const handleSave = (formData) => {
    if (editingGroup) {
      updateGroup.mutate({ id: editingGroup.id, ...formData })
    } else {
      createGroup.mutate(formData)
    }
  }

  const handleEdit = (group) => { setEditingGroup(group); setShowModal(true) }
  const handleDelete = (group) => {
    if (confirm(t('group.delete_group_name_members_will_be_unassigned', { name: group.name }))) deleteGroup.mutate(group.id)
  }

  return (
    <div>
      <div className="flex flex-col sm:flex-row justify-between items-start sm:items-center gap-3 mb-4">
        <div>
          <h2 className="text-lg font-display font-bold flex items-center gap-2"><FolderOpen size={18} /> {t('oidcGroup.groups')}</h2>
          <p className="text-[var(--brand-text-muted)] text-sm mt-0.5">{t('group.organize_users_into_groups_with_designated_approvers')}</p>
        </div>
        <button onClick={() => { setEditingGroup(null); setShowModal(true) }} className="flex items-center gap-2 bg-[var(--brand-primary)] hover:bg-[var(--brand-primary)] text-[var(--brand-on-primary)] px-3 py-1.5 rounded-md font-medium transition-colors text-sm">
          <Plus size={14} /> {t('group.new_group')}
        </button>
      </div>

      <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] overflow-hidden">
        <div className="overflow-x-auto" tabIndex={0} aria-label={t('group.groups_table')}>
          <Table className="w-full min-w-[500px]">
            <thead className="bg-[var(--brand-input-bg)]">
              <tr>
                <th className="text-left py-3 px-3 md:px-4 text-[var(--brand-text-secondary)] font-medium text-xs md:text-sm">{t('group.group')}</th>
                <th className="text-left py-3 px-3 md:px-4 text-[var(--brand-text-secondary)] font-medium text-xs md:text-sm">{t('group.owner')}</th>
                <th className="text-left py-3 px-3 md:px-4 text-[var(--brand-text-secondary)] font-medium text-xs md:text-sm">{t('controlled.members')}</th>
                <th className="text-right py-3 px-3 md:px-4 text-[var(--brand-text-secondary)] font-medium text-xs md:text-sm">{t('common.actions')}</th>
              </tr>
            </thead>
            <tbody>
              {isLoading ? (
                <tr><td colSpan={4} className="py-8 text-center text-[var(--brand-text-muted)] text-sm"><PageState kind="loading" className="flex items-center justify-center gap-2"><RefreshCw size={14} className="animate-spin" />{t('common.loading')}</PageState></td></tr>
              ) : !groupsList?.length ? (
                <tr><td colSpan={4} className="py-8 text-center text-[var(--brand-text-muted)] text-sm">{t('group.no_groups_yet')}</td></tr>
              ) : (
                groupsList.map(group => (
                  <tr key={group.id} className="border-t border-[var(--brand-card-border)] hover:bg-[var(--brand-input-bg)]/50 transition-colors">
                    <td className="py-3 px-3 md:px-4">
                      <p className="font-medium text-sm">{group.name}</p>
                      {group.description && <p className="text-xs text-[var(--brand-text-muted)]">{group.description}</p>}
                    </td>
                    <td className="py-3 px-3 md:px-4 text-sm text-[var(--brand-text-secondary)]">
                      {group.owner_username || <span className="text-[var(--brand-text-muted)]">—</span>}
                    </td>
                    <td className="py-3 px-3 md:px-4">
                      <span className="inline-flex items-center gap-1 text-sm text-[var(--brand-text-secondary)]">
                        <Users size={13} /> {group.member_count}
                      </span>
                    </td>
                    <td className="py-3 px-3 md:px-4 text-right">
                      <div className="flex justify-end gap-1">
                        <button onClick={() => handleEdit(group)} className="p-1.5 rounded-md hover:bg-[var(--brand-input-bg)] text-[var(--brand-text-secondary)] hover:text-white transition-colors" title={t('common.edit')}><Edit2 size={14} /></button>
                        <button onClick={() => handleDelete(group)} className="p-1.5 rounded-md hover:bg-red-900/50 text-[var(--brand-text-secondary)] hover:text-red-400 transition-colors" title={t('common.delete')}><Trash2 size={14} /></button>
                      </div>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </Table>
        </div>
      </div>

      {showModal && (
        <GroupModal
          group={editingGroup}
          operatorAdmins={operatorAdmins}
          onClose={() => { setShowModal(false); setEditingGroup(null) }}
          onSave={handleSave}
        />
      )}
    </div>
  )
}
