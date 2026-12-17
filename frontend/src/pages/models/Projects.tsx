import { requestMessage } from '../../i18n/requestError'
import type { Translate } from '../../i18n/translate'
import { useTranslation } from '../../contexts/I18nContext'
import PageState from '../../components/ui/PageState'
import { displayName } from '../../utils/displayName'
import { useState, useRef } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { projects } from '../../api'
import { canDo } from '../../permissions'
import { FolderKanban, Plus, X, Trash2, Archive, ChevronLeft, Download, Upload } from 'lucide-react'
import toast from 'react-hot-toast'
import { formatDate } from '../../utils/shared'
import { DialogSurface } from '../../components/ui'

const STATUS_BADGES = {
  active: 'bg-green-600/20 text-green-400',
  completed: 'bg-blue-600/20 text-blue-400',
  paused: 'bg-yellow-600/20 text-yellow-400',
  archived: 'bg-[var(--brand-card-border)]/30 text-[var(--brand-muted)]',
}

export function projectStatus(value: string, t: Translate) {
  if (t.locale === 'en') return value
  switch (value) {
    case 'active': return t('library.active')
    case 'completed': return t('library.completed')
    case 'paused': return t('library.paused')
    case 'archived': return t('library.archived')
    default: return value
  }
}

const STATUS_OPTIONS = ['active', 'completed', 'paused', 'archived']

const DEFAULT_COLORS = [
  '#6366f1', '#8b5cf6', '#ec4899', '#f43f5e', '#f97316',
  '#eab308', '#22c55e', '#14b8a6', '#06b6d4', '#3b82f6',
]

export function CreateProjectModal({ onClose, onCreate }) {
  const { t } = useTranslation()
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [color, setColor] = useState('#6366f1')
  const [expectedParts, setExpectedParts] = useState('')

  const handleSubmit = (e) => {
    e.preventDefault()
    if (!name.trim()) return
    onCreate({
      name: name.trim(),
      description: description.trim() || null,
      color,
      expected_parts: expectedParts ? parseInt(expectedParts) : null,
    })
  }

  return (
    <div className="fixed inset-0 bg-black/50 flex items-center justify-center z-50 p-4 max-sm:p-0" onClick={onClose}>
      <DialogSurface role="dialog" aria-modal="true" aria-labelledby="new-project-modal-title" className="bg-[var(--brand-card-bg)] rounded-xl border border-[var(--brand-card-border)] w-full max-w-md p-4 sm:p-6 max-sm:h-full max-sm:max-w-none max-sm:rounded-none max-sm:overflow-y-auto" onClick={e => e.stopPropagation()}>
        <div className="flex items-center justify-between mb-4">
          <h2 id="new-project-modal-title" className="text-lg font-semibold flex items-center gap-2"><FolderKanban size={18} aria-hidden="true" /> {t('library.new_project')}</h2>
          <button onClick={onClose} aria-label={t('library.close_new_project_dialog')} className="text-[var(--brand-muted)] hover:text-white max-sm:min-h-11 max-sm:min-w-11 max-sm:flex max-sm:items-center max-sm:justify-center"><X size={20} aria-hidden="true" /></button>
        </div>
        <form onSubmit={handleSubmit} className="space-y-4">
          <div>
            <label className="block text-xs text-[var(--brand-muted)] mb-1">{t('product.name')}</label>
            <input
              type="text"
              value={name}
              onChange={e => setName(e.target.value)}
              className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm"
              placeholder={t('library.project_name')}
              autoFocus
            />
          </div>
          <div>
            <label className="block text-xs text-[var(--brand-muted)] mb-1">{t('product.description')}</label>
            <textarea
              value={description}
              onChange={e => setDescription(e.target.value)}
              rows={2}
              className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm resize-none"
              placeholder={t('library.optional_description')}
            />
          </div>
          <div>
            <label className="block text-xs text-[var(--brand-muted)] mb-1">{t('spools.color')}</label>
            <div className="flex flex-wrap gap-2">
              {DEFAULT_COLORS.map(c => (
                <button
                  key={c}
                  type="button"
                  aria-label={t('library.colour_c', { c })}
                  aria-pressed={color === c}
                  onClick={() => setColor(c)}
                  className={`w-7 h-7 rounded-full border-2 transition-all ${color === c ? 'border-white scale-110' : 'border-transparent'}`}
                  style={{ backgroundColor: c }}
                />
              ))}
            </div>
          </div>
          <div>
            <label className="block text-xs text-[var(--brand-muted)] mb-1">{t('library.expected_parts')}</label>
            <input
              type="number"
              value={expectedParts}
              onChange={e => setExpectedParts(e.target.value)}
              min="0"
              className="w-full bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-3 py-2 text-sm"
              placeholder={t('order.optional')}
            />
          </div>
          <div data-modal-footer className="flex justify-end gap-2 pt-2 max-sm:sticky max-sm:bottom-0 max-sm:z-10 max-sm:bg-[var(--brand-card-bg)] max-sm:pb-[calc(0.75rem+env(safe-area-inset-bottom))]">
            <button type="button" onClick={onClose} className="px-4 py-2 rounded-md text-sm text-[var(--brand-muted)] hover:text-white transition-colors">{t('common.cancel')}</button>
            <button type="submit" disabled={!name.trim()} className="px-4 py-2 bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] rounded-md text-sm text-white disabled:opacity-50 transition-colors">{t('common.create')}</button>
          </div>
        </form>
      </DialogSurface>
    </div>
  )
}

export function ProjectDetail({ project, onClose, onDelete }) {
  const { t, formatLocale } = useTranslation()
  const queryClient = useQueryClient()
  const { data: detail, isLoading } = useQuery({
    queryKey: ['project', project.id],
    queryFn: () => projects.get(project.id),
  })

  const updateMutation = useMutation({
    mutationFn: (data: Parameters<typeof projects.update>[1]) => projects.update(project.id, data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['projects'] })
      queryClient.invalidateQueries({ queryKey: ['project', project.id] })
      toast.success(t('library.project_updated'))
    },
    onError: () => toast.error(t('library.failed_to_update')),
  })

  const [editStatus, setEditStatus] = useState(null)
  const exportZip = useMutation({
    mutationFn: () => projects.exportZip(project.id, detail.name),
    onSuccess: ({ count }) => toast.success(count
      ? t('library.project_exported_count_oversized_files_left', { count })
      : t('library.project_exported')),
    onError: (err: Error) => toast.error(requestMessage(err, t) || t('stock.export_failed')),
  })
  const omitted = exportZip.data


  const archives = detail?.archives || []

  return (
    <div className="fixed inset-0 bg-black/50 flex items-end sm:items-center justify-center z-50 p-0 sm:p-4" onClick={onClose}>
      <DialogSurface role="dialog" aria-modal="true" aria-labelledby="project-detail-modal-title" className="bg-[var(--brand-card-bg)] rounded-t-xl sm:rounded-xl border border-[var(--brand-card-border)] w-full max-w-lg p-4 sm:p-6 max-h-[90vh] overflow-y-auto max-sm:h-full max-sm:max-h-none max-sm:max-w-none max-sm:rounded-none" onClick={e => e.stopPropagation()}>
        <div className="flex items-center justify-between mb-4">
          <div className="flex items-center gap-3 min-w-0">
            <div className="w-4 h-4 rounded-full shrink-0" style={{ backgroundColor: detail?.color || project.color || '#6366f1' }} />
            <h2 id="project-detail-modal-title" className="text-lg font-semibold truncate">{detail?.name || project.name}</h2>
          </div>
          <button onClick={onClose} aria-label={t('library.close_project_details')} className="text-[var(--brand-muted)] hover:text-white max-sm:min-h-11 max-sm:min-w-11 max-sm:flex max-sm:items-center max-sm:justify-center"><X size={20} aria-hidden="true" /></button>
        </div>

        {isLoading ? (
          <PageState kind="loading" className="text-center py-8 text-[var(--brand-muted)]">{t('common.loading')}</PageState>
        ) : detail ? (
          <>
            {/* Info grid */}
            <div className="grid grid-cols-2 gap-3 text-sm mb-4">
              <div>
                <span className="text-[var(--brand-muted)] text-xs">{t('common.status')}</span>
                {canDo('printers.edit') ? (
                  <select
                    value={editStatus ?? detail.status}
                    onChange={e => {
                      setEditStatus(e.target.value)
                      updateMutation.mutate({ status: e.target.value })
                    }}
                    className="mt-0.5 bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded px-2 py-1 text-xs w-full"
                  >
                    {STATUS_OPTIONS.map(s => (
                      <option key={projectStatus(s, t)} value={projectStatus(s, t)}>{projectStatus(s, t)}</option>
                    ))}
                  </select>
                ) : (
                  <p><span className={`px-2 py-0.5 rounded text-xs ${STATUS_BADGES[detail.status] || 'bg-[var(--brand-input-bg)] text-[var(--brand-muted)]'}`}>{projectStatus(detail.status, t)}</span></p>
                )}
              </div>
              <div>
                <span className="text-[var(--brand-muted)] text-xs">{t('library.parts')}</span>
                <p>{detail.archive_count}{detail.expected_parts ? ` / ${detail.expected_parts}` : ''}</p>
              </div>
              <div>
                <span className="text-[var(--brand-muted)] text-xs">{t('library.created')}</span>
                <p className="text-xs">{formatDate(detail.created_at, formatLocale)}</p>
              </div>
              <div>
                <span className="text-[var(--brand-muted)] text-xs">{t('library.updated')}</span>
                <p className="text-xs">{formatDate(detail.updated_at, formatLocale)}</p>
              </div>
            </div>

            {detail.description && (
              <div className="mb-4">
                <span className="text-[var(--brand-muted)] text-xs">{t('product.description')}</span>
                <p className="text-sm mt-0.5">{detail.description}</p>
              </div>
            )}

            {/* Linked archives */}
            <div className="mb-4">
              <span className="text-[var(--brand-muted)] text-xs">{t('library.linked_archives_count', { count: archives.length })}</span>
              {archives.length === 0 ? (
                <p className="text-sm text-[var(--brand-muted)] mt-1">{t('library.no_archives_linked_yet')}</p>
              ) : (
                <div className="mt-1 space-y-1 max-h-[200px] overflow-y-auto">
                  {archives.map(a => (
                    <div key={a.id} className="flex items-center gap-2 px-2 py-1.5 bg-[var(--brand-input-bg)]/50 rounded text-xs">
                      <Archive size={12} className="text-[var(--brand-muted)] shrink-0" />
                      <span className="truncate flex-1">{displayName(a, t('common.unnamed_print'))}</span>
                      <span className="text-[var(--brand-muted)]">{a.printer_nickname || a.printer_name || '--'}</span>
                    </div>
                  ))}
                </div>
              )}
            </div>

            {/* Export */}
            {canDo('printers.edit') && (
              <>
                <button
                  onClick={() => exportZip.mutate()}
                  disabled={exportZip.isPending}
                  className="w-full mb-2 py-2 rounded-md text-sm bg-[var(--brand-input-bg)] hover:bg-[var(--brand-card-border)] transition-colors flex items-center justify-center gap-2"
                >
                  <Download size={14} /> {t('library.export_zip')}
                </button>
                {omitted && omitted.count > 0 && (
                  <div role="status" className="mb-2 rounded-md border border-amber-500/40 bg-amber-500/10 p-3 text-xs text-amber-200">
                    <p className="font-medium mb-1">{t('library.count_files_were_left_out_because', { count: omitted.count })}</p>
                    <ul className="list-disc pl-4 space-y-0.5">
                      {omitted.names.map((name, idx) => <li key={idx}>{name}</li>)}
                    </ul>
                    <p>{t('library.the_full_list_is_in_project')}</p>
                  </div>
                )}
              </>
            )}

            {/* Delete */}
            {canDo('printers.delete') && (
              <button
                onClick={() => { onDelete(project.id); onClose() }}
                className="w-full py-2 rounded-md text-sm text-red-400 bg-red-600/10 hover:bg-red-600/20 transition-colors flex items-center justify-center gap-2"
              >
                <Trash2 size={14} /> {t('library.archive_project')}
              </button>
            )}
          </>
        ) : null}
      </DialogSurface>
    </div>
  )
}

export default function ProjectsPage() {
  const { t, formatLocale } = useTranslation()
  const queryClient = useQueryClient()
  const [showCreate, setShowCreate] = useState(false)
  const [selected, setSelected] = useState(null)
  const [filterStatus, setFilterStatus] = useState('')

  const { data: projectList, isLoading } = useQuery({
    queryKey: ['projects', filterStatus],
    queryFn: () => projects.list(filterStatus || undefined),
  })

  const createMutation = useMutation({
    mutationFn: (data: Parameters<typeof projects.create>[0]) => projects.create(data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['projects'] })
      setShowCreate(false)
      toast.success(t('library.project_created'))
    },
    onError: () => toast.error(t('library.failed_to_create_project')),
  })

  const deleteMutation = useMutation({
    mutationFn: (id: Parameters<typeof projects.delete>[0]) => projects.delete(id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['projects'] })
      toast.success(t('library.project_archived'))
    },
    onError: () => toast.error(t('library.failed_to_archive_project')),
  })

  const importInput = useRef<HTMLInputElement>(null)
  const importMutation = useMutation({
    mutationFn: (file: File) => projects.importZip(file),
    onSuccess: (result) => {
      if (!result) return // 401: fetchAPI already redirected to login
      queryClient.invalidateQueries({ queryKey: ['projects'] })
      toast.success(t('library.imported_name_with_count_archives', { name: result.name, count: result.archives }))
    },
    onError: (err: Error) => toast.error(requestMessage(err, t) || t('library.import_failed')),
  })

  const items = projectList || []

  return (
    <div className="p-4 md:p-6">
      {/* Header */}
      <div className="flex items-center justify-between mb-4 md:mb-6">
        <div className="flex items-center gap-3">
          <FolderKanban className="text-[var(--brand-primary)]" size={24} />
          <div>
            <h1 className="text-xl md:text-2xl font-display font-bold">{t('nav.projects')}</h1>
            <p className="text-[var(--brand-muted)] text-sm mt-1">{t('library.count_projects', { count: items.length })}</p>
            <p className="text-[var(--brand-muted)] text-xs mt-1" data-testid="page-purpose">{t('library.a_project_groups_archived_prints_that')}</p>
          </div>
        </div>
        {canDo('printers.edit') && (
          <div className="flex items-center gap-2">
          <input
            ref={importInput}
            type="file"
            accept=".zip,application/zip"
            className="hidden"
            aria-label={t('library.import_project_zip')}
            onChange={e => {
              const file = e.target.files?.[0]
              if (file) importMutation.mutate(file)
              e.target.value = ''
            }}
          />
          <button
            onClick={() => importInput.current?.click()}
            disabled={importMutation.isPending}
            className="flex items-center gap-1.5 px-3 py-2 bg-[var(--brand-input-bg)] hover:bg-[var(--brand-card-border)] rounded-md text-sm transition-colors disabled:opacity-50"
          >
            <Upload size={16} /> {importMutation.isPending ? t('library.importing') : t('common.import')}
          </button>
          <button
            onClick={() => setShowCreate(true)}
            className="flex items-center gap-1.5 px-3 py-2 bg-[var(--brand-primary)] hover:bg-[var(--brand-primary-hover)] rounded-md text-sm text-white transition-colors"
          >
            <Plus size={16} /> {t('library.new')}
          </button>
          </div>
        )}
      </div>

      {/* Filters */}
      <div className="flex items-center gap-2 mb-4">
        <select aria-label={t('order.filter_by_status')}
          value={filterStatus}
          onChange={e => setFilterStatus(e.target.value)}
          className="bg-[var(--brand-input-bg)] border border-[var(--brand-card-border)] rounded-md px-2 py-2 text-sm"
        >
          <option value="">{t('order.all_statuses')}</option>
          {STATUS_OPTIONS.map(s => (
            <option key={projectStatus(s, t)} value={projectStatus(s, t)}>{t.locale === 'en' ? s.charAt(0).toUpperCase() + s.slice(1) : projectStatus(s, t)}</option>
          ))}
        </select>
      </div>

      {/* Content */}
      {isLoading ? (
        <PageState kind="loading" className="text-center py-12 text-[var(--brand-muted)]">{t('common.loading')}</PageState>
      ) : items.length === 0 ? (
        <PageState kind="empty" className="text-center py-12 text-[var(--brand-muted)]">
          <FolderKanban size={40} className="mx-auto mb-3 opacity-30" />
          <p>{t('library.no_projects_yet')}</p>
          <p className="text-xs mt-1">{t('library.create_a_project_to_group_related')}</p>
        </PageState>
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-4">
          {items.map(project => (
            <button
              key={project.id}
              onClick={() => setSelected(project)}
              className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-4 text-left hover:border-[var(--brand-card-border)] transition-colors"
            >
              <div className="flex items-start justify-between mb-2">
                <div className="flex items-center gap-2 min-w-0">
                  <div className="w-3 h-3 rounded-full shrink-0" style={{ backgroundColor: project.color || '#6366f1' }} />
                  <span className="font-medium text-sm truncate">{project.name}</span>
                </div>
                <span className={`px-2 py-0.5 rounded text-xs shrink-0 ml-2 ${STATUS_BADGES[project.status] || 'bg-[var(--brand-input-bg)] text-[var(--brand-muted)]'}`}>
                  {projectStatus(project.status, t)}
                </span>
              </div>
              {project.description && (
                <p className="text-xs text-[var(--brand-muted)] mb-3 line-clamp-2">{project.description}</p>
              )}
              <div className="flex items-center justify-between text-xs text-[var(--brand-muted)] mt-auto pt-2 border-t border-[var(--brand-card-border)]">
                <span className="flex items-center gap-1">
                  <Archive size={12} />
                  {t('library.count_parts', { count: project.archive_count || 0 })}
                  {project.expected_parts ? ` / ${project.expected_parts}` : ''}
                </span>
                <span>{formatDate(project.updated_at, formatLocale)}</span>
              </div>
            </button>
          ))}
        </div>
      )}

      {/* Create modal */}
      {showCreate && (
        <CreateProjectModal
          onClose={() => setShowCreate(false)}
          onCreate={(data) => createMutation.mutate(data)}
        />
      )}

      {/* Detail modal */}
      {selected && (
        <ProjectDetail
          project={selected}
          onClose={() => setSelected(null)}
          onDelete={(id) => deleteMutation.mutate(id)}
        />
      )}
    </div>
  )
}
