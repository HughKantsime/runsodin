import { useTranslation } from '../../contexts/I18nContext'
import CheckTarget from '../ui/CheckTarget'
import { canDo } from '../../permissions'
import { materialLabel } from '../../utils/shared'
import SpoolCard from './SpoolCard'

import type { Spool, Printer, CustomFieldDefinition } from '../../types'

// 328px reserves a 300px card plus the 28px selection gutter; narrow phones
// may use the full available width. Columns follow the container, not the viewport.
interface SpoolGridProps {
  deliveryCounts?: Record<number, number>
  spools: Spool[]
  printers?: Printer[]
  sortBy: string
  group?: string
  board?: boolean
  summary?: { key: string | null; count: number }[]
  locations?: string[]
  onMove?: (id: number, name: string | null) => void
  groupByPrinter: boolean
  searchQuery: string
  selectedSpools: Set<number>
  onToggleSelect: (id: number) => void
  onLoad: (spool: Spool) => void
  onUnload: (spool: Spool) => void
  onUse: (spool: Spool) => void
  onArchive: (spool: Spool) => void
  onEdit: (spool: Spool) => void
  onSetSealed?: (change: { id: number; sealed: boolean }) => void
  onDry: (spool: Spool) => void
  customFieldDefs?: CustomFieldDefinition[]
}
export default function SpoolGrid({ deliveryCounts, spools, printers, sortBy, groupByPrinter, group, board, summary, locations = [], onMove, searchQuery, selectedSpools, onToggleSelect, onLoad, onUnload, onUse, onArchive, onEdit, onSetSealed, onDry, customFieldDefs }: SpoolGridProps) {
  const { t, formatLocale } = useTranslation()
  if (!spools || spools.length === 0) return null

  let sorted = [...spools]

  if (searchQuery.trim()) {
    const q = searchQuery.toLowerCase()
    sorted = sorted.filter(s =>
      (s.filament_brand || '').toLowerCase().includes(q) ||
      (s.filament_name || '').toLowerCase().includes(q) ||
      (s.color_name || '').toLowerCase().includes(q) ||
      (s.filament_material || '').toLowerCase().includes(q)
    )
  }

  if (sortBy === 'printer') {
    sorted.sort((a, b) => {
      if (a.location_printer_id !== b.location_printer_id) return (a.location_printer_id || 999) - (b.location_printer_id || 999)
      return (a.location_slot || 999) - (b.location_slot || 999)
    })
  } else if (sortBy === 'name') {
    sorted.sort((a, b) => `${a.filament_brand} ${a.filament_name}`.localeCompare(`${b.filament_brand} ${b.filament_name}`, formatLocale))
  } else if (sortBy === 'remaining') {
    sorted.sort((a, b) => (a.percent_remaining || 0) - (b.percent_remaining || 0))
  } else if (sortBy === 'material') {
    sorted.sort((a, b) => (a.filament_material || '').localeCompare(b.filament_material || '', formatLocale))
  }

  const movable = (spool: Spool) => board && !spool.location_printer_id && spool.org_write_allowed !== false && canDo('spools.edit')
  const shelves = Array.from(new Set([...locations, ...sorted.map(s => s.storage_location).filter(Boolean)]))
  function SpoolItem({ spool }) {
    return (
      <div className="relative min-w-0" draggable={Boolean(movable(spool))}
        onDragStart={e => { if (movable(spool)) e.dataTransfer.setData('application/x-odin-spool', String(spool.id)) }}>
        {canDo('spools.edit') && (
          <CheckTarget className="absolute top-3 left-3 z-10"><input type="checkbox" aria-label={t('printers.select', { name: spool.filament_name || spool.qr_code || t('spools.number', { id: spool.id }) })} checked={selectedSpools.has(spool.id)} onChange={() => onToggleSelect(spool.id)} className="absolute top-3 left-3 z-10 rounded border-[var(--brand-card-border)]" /></CheckTarget>
        )}
        <div className={canDo('spools.edit') ? 'pl-7' : ''}>
          <SpoolCard deliveryCount={deliveryCounts?.[spool.id]} spool={spool} onLoad={onLoad} onUnload={onUnload} onUse={onUse} onArchive={onArchive} onEdit={onEdit} onDry={onDry} onSetSealed={onSetSealed} printers={printers} customFieldDefs={customFieldDefs} />
          {movable(spool) && <label className="block text-sm mt-1">{t('spools.move')}
            <select aria-label={t('spools.move_label', { name: spool.qr_code || spool.id })} className="block max-w-full" value={spool.storage_location || ''}
              onChange={e => onMove?.(spool.id, e.target.value || null)}>
              <option value="">{t('spools.no_location')}</option>
              {shelves.map(name => <option key={name} value={name}>{name}</option>)}
            </select></label>}
        </div>
      </div>
    )
  }

  if (board) {
    const loaded = new Map<number, Spool[]>()
    const stored = new Map<string | null, Spool[]>([...shelves.map(s => [s, []] as [string, Spool[]]), [null, []]])
    for (const spool of sorted) {
      if (spool.location_printer_id) {
        const rows = loaded.get(spool.location_printer_id) || []
        rows.push(spool)
        loaded.set(spool.location_printer_id, rows)
      } else stored.get(spool.storage_location || null).push(spool)
    }
    return <div className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,328px),1fr))] items-start gap-4">
      {Array.from(stored, ([name, rows]) => <section key={JSON.stringify(name)} className="min-w-0 min-h-24 p-2 rounded border"
        onDragOver={e => { if (e.dataTransfer.types.includes('application/x-odin-spool')) e.preventDefault() }}
        onDrop={e => {
          e.preventDefault()
          const id = Number(e.dataTransfer.getData('application/x-odin-spool'))
          const spool = sorted.find(s => s.id === id)
          if (spool && movable(spool) && spool.storage_location !== name) onMove?.(id, name)
        }}>
        <h3 className="break-words">{name || t('spools.no_location')} ({rows.length})</h3>
        {rows.map(spool => <SpoolItem key={spool.id} spool={spool} />)}
      </section>)}
      {Array.from(loaded, ([id, rows]) => <section key={`printer-${id}`} className="min-w-0">
        <h3 className="break-words">{printers?.find(p => p.id === id)?.name || t('spools.printer', { id })} ({rows.length})</h3>
        {rows.map(spool => <SpoolItem key={spool.id} spool={spool} />)}
      </section>)}
    </div>
  }

  if (group && ['material', 'brand', 'storage_location'].includes(group)) {
    const buckets = new Map<string | null, Spool[]>()
    for (const spool of sorted) {
      const key = group === 'material' ? spool.filament_material : group === 'brand' ? spool.filament_brand : spool.storage_location
      const rows = buckets.get(key) || []
      rows.push(spool)
      buckets.set(key, rows)
    }
    const counts = new Map(summary?.map(({ key, count }) => [key, count]))
    return <>{Array.from(buckets, ([key, rows]) => <section key={JSON.stringify(key)} className="mb-4">
      <h3 className="break-words">{group === 'material' && key ? materialLabel(key) : key || t('spools.unspecified')} ({counts.get(key) ?? rows.length})</h3>
      <div className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,328px),1fr))] gap-4">
        {rows.map(spool => <SpoolItem key={spool.id} spool={spool} />)}
      </div></section>)}</>
  }

  if (groupByPrinter && (group === 'printer' || sortBy === 'printer')) {
    // A printer name can match a translated fallback. Keep the grouping independent of the label.
    const groups = new Map<string | number | null, Spool[]>()
    sorted.forEach(s => {
      const printer = printers?.find(p => p.id === s.location_printer_id)
      const key = s.location_printer_id ? printer?.nickname || printer?.name || s.location_printer_id : null
      const rows = groups.get(key) ?? []
      rows.push(s)
      groups.set(key, rows)
    })

    return (
      <>
        {Array.from(groups, ([group, groupSpools]) => (
          <div key={JSON.stringify(group)} className="mb-4 md:mb-6">
            <h3 className="text-base md:text-lg font-semibold text-[var(--brand-text-secondary)] mb-3">{group == null ? t('jobs.unassigned') : typeof group === 'number' ? t('spools.printer', { id: group }) : group} ({groupSpools.length})</h3>
            <div className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,328px),1fr))] gap-4">
              {groupSpools.map(spool => <SpoolItem key={spool.id} spool={spool} />)}
            </div>
          </div>
        ))}
      </>
    )
  }

  return (
    <div className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,328px),1fr))] gap-4">
      {sorted.map(spool => <SpoolItem key={spool.id} spool={spool} />)}
    </div>
  )
}
