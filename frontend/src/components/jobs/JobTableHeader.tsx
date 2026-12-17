import { useTranslation } from '../../contexts/I18nContext'
import CheckTarget from '../ui/CheckTarget'
import { ArrowUp, ArrowDown, ArrowUpDown } from 'lucide-react'

function SortIcon({ field, sortField, sortDirection }: { field: string; sortField: string; sortDirection: string }) {
  if (sortField !== field) return <ArrowUpDown size={12} className="opacity-30" />
  return sortDirection === 'asc' ? <ArrowUp size={12} /> : <ArrowDown size={12} />
}

function SortTh({ label, field, sortField, sortDirection, onSort, className = '' }: { label: string; field: string; sortField: string; sortDirection: string; onSort: (field: string) => void; className?: string }) {
  return (
    <th scope="col" className={`px-3 md:px-4 py-3 text-left text-xs font-semibold text-[var(--brand-text-secondary)] tracking-wide cursor-pointer hover:text-[var(--brand-text-primary)] select-none ${className}`} onClick={() => onSort(field)}>
      <div className="flex items-center gap-1">{label} <SortIcon field={field} sortField={sortField} sortDirection={sortDirection} /></div>
    </th>
  )
}

export default function JobTableHeader({ sortField, sortDirection, onSort, allSelected, onSelectAll }: { sortField: string; sortDirection: string; onSort: (field: string) => void; allSelected: boolean; onSelectAll: () => void }) {
  const { t } = useTranslation()
  return (
    <thead className="bg-[var(--brand-content-bg)] border-b border-[var(--brand-card-border)]">
      <tr>
        <th scope="col" className="px-2 py-3 w-10">
          <div className="flex items-center gap-1">
            <CheckTarget><input type="checkbox" checked={allSelected} onChange={onSelectAll} className="h-6 w-6 shrink-0 rounded border-[var(--brand-text-muted)]" aria-label={t('jobs.select_all')} /></CheckTarget>
            <button type="button" onClick={() => onSort('queue')} className="text-xs text-[var(--brand-text-secondary)] hover:text-[var(--brand-text-primary)] flex items-center justify-center min-h-6 min-w-6" aria-label={t('jobs.queue_sort')} title={t('jobs.queue_order')}>
              # <SortIcon field="queue" sortField={sortField} sortDirection={sortDirection} />
            </button>
          </div>
        </th>
        <SortTh label={t('common.status')} field="status" sortField={sortField} sortDirection={sortDirection} onSort={onSort} />
        <SortTh label={t('jobs.item')} field="item_name" sortField={sortField} sortDirection={sortDirection} onSort={onSort} />
        <SortTh label={t('jobs.pri')} field="priority" sortField={sortField} sortDirection={sortDirection} onSort={onSort} className="hidden xl:table-cell" />
        <SortTh label={t('common.printer')} field="printer" sortField={sortField} sortDirection={sortDirection} onSort={onSort} />
        <th scope="col" className="px-3 md:px-4 py-3 text-left text-xs font-semibold text-[var(--brand-text-secondary)] tracking-wide hidden xl:table-cell">{t('jobs.colors')}</th>
        <SortTh label={t('jobs.duration')} field="duration_hours" sortField={sortField} sortDirection={sortDirection} onSort={onSort} className="hidden md:table-cell" />
        <SortTh label={t('jobs.scheduled')} field="scheduled_start" sortField={sortField} sortDirection={sortDirection} onSort={onSort} className="hidden lg:table-cell" />
        <th scope="col" className="px-3 md:px-4 py-3 text-left text-xs font-semibold text-[var(--brand-text-secondary)] tracking-wide">{t('common.actions')}</th>
      </tr>
    </thead>
  )
}
