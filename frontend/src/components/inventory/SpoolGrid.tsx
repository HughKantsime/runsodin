import CheckTarget from '../ui/CheckTarget'
import { canDo } from '../../permissions'
import SpoolCard from './SpoolCard'

import type { Spool, Printer, CustomFieldDefinition } from '../../types'

// 328px reserves a 300px card plus the 28px selection gutter; narrow phones
// may use the full available width. Columns follow the container, not the viewport.
interface SpoolGridProps {
  spools: Spool[]
  printers?: Printer[]
  sortBy: string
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
export default function SpoolGrid({ spools, printers, sortBy, groupByPrinter, searchQuery, selectedSpools, onToggleSelect, onLoad, onUnload, onUse, onArchive, onEdit, onSetSealed, onDry, customFieldDefs }: SpoolGridProps) {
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
    sorted.sort((a, b) => `${a.filament_brand} ${a.filament_name}`.localeCompare(`${b.filament_brand} ${b.filament_name}`))
  } else if (sortBy === 'remaining') {
    sorted.sort((a, b) => (a.percent_remaining || 0) - (b.percent_remaining || 0))
  } else if (sortBy === 'material') {
    sorted.sort((a, b) => (a.filament_material || '').localeCompare(b.filament_material || ''))
  }

  function SpoolItem({ spool }) {
    return (
      <div className="relative">
        {canDo('spools.edit') && (
          <CheckTarget className="absolute top-3 left-3 z-10"><input type="checkbox" aria-label={`Select ${spool.filament_name || spool.qr_code || `spool ${spool.id}`}`} checked={selectedSpools.has(spool.id)} onChange={() => onToggleSelect(spool.id)} className="absolute top-3 left-3 z-10 rounded border-[var(--brand-card-border)]" /></CheckTarget>
        )}
        <div className={canDo('spools.edit') ? 'pl-7' : ''}>
          <SpoolCard spool={spool} onLoad={onLoad} onUnload={onUnload} onUse={onUse} onArchive={onArchive} onEdit={onEdit} onDry={onDry} onSetSealed={onSetSealed} printers={printers} customFieldDefs={customFieldDefs} />
        </div>
      </div>
    )
  }

  if (groupByPrinter && sortBy === 'printer') {
    const groups: Record<string, Spool[]> = {}
    sorted.forEach(s => {
      const key = s.location_printer_id
        ? (printers?.find(p => p.id === s.location_printer_id)?.nickname || printers?.find(p => p.id === s.location_printer_id)?.name || `Printer ${s.location_printer_id}`)
        : 'Unassigned'
      if (!groups[key]) groups[key] = []
      groups[key].push(s)
    })

    return (
      <>
        {Object.entries(groups).map(([group, groupSpools]) => (
          <div key={group} className="mb-4 md:mb-6">
            <h3 className="text-base md:text-lg font-semibold text-[var(--brand-text-secondary)] mb-3">{group}</h3>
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
