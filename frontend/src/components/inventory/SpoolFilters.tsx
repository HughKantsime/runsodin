import type { Filament, Spool, SpoolListFilters } from '../../types'
import { materialLabel } from '../../utils/shared'

const selectors = ['material', 'brand', 'storage_location', 'sealed', 'low_stock'] as const
export const filterKeys = [...selectors, 'color', 'color_distance'] as const
const column = { material: 'filament_material', brand: 'filament_brand', storage_location: 'storage_location' } as const
const label = { material: 'Material', brand: 'Brand', storage_location: 'Location', sealed: 'Sealed', low_stock: 'Low stock', color: 'Colour' }

// CIE76 uses Euclidean distance in CIELAB (D65), as on the inventory API.
function lab(hex: string) {
  const rgb = hex.replace(/^#/, '')
  if (!/^[a-f0-9]{6}$/i.test(rgb)) return null
  const [r, g, b] = [0, 2, 4].map(i => {
    const v = parseInt(rgb.slice(i, i + 2), 16) / 255
    return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4
  })
  const [x, y, z] = [
    (0.4124564 * r + 0.3575761 * g + 0.1804375 * b) / 0.95047,
    0.2126729 * r + 0.7151522 * g + 0.072175 * b,
    (0.0193339 * r + 0.119192 * g + 0.9503041 * b) / 1.08883,
  ].map(v => v > (6 / 29) ** 3 ? Math.cbrt(v) : v / (3 * (6 / 29) ** 2) + 4 / 29)
  return [116 * y - 16, 500 * (x - y), 200 * (y - z)]
}

export function matchingSpools(spools: Spool[], filters: SpoolListFilters, filaments: Filament[]) {
  const terms = (filters.q || '').trim().toLowerCase().split(/\s+/).filter(Boolean)
  const wanted = filters.color && lab(filters.color)
  const library = new Map(filaments.map(f => [String(f.id).replace(/^lib_/, ''), f.color_hex]))
  return spools.filter(spool => {
    for (const key of ['brand', 'material', 'storage_location'] as const) {
      if (filters[key] !== undefined && !filters[key].toLowerCase().split(',').map(s => s.trim()).includes((spool[column[key]] || '').toLowerCase())) return false
    }
    if (filters.sealed && spool.sealed !== (filters.sealed === 'true')) return false
    if (filters.low_stock && !!spool.is_low_stock !== (filters.low_stock === 'true')) return false
    if (filters.color) {
      const color = lab(spool.color_hex || spool.filament_color_hex || library.get(String(spool.filament_id)) || '')
      if (!color || !wanted || Math.hypot(...color.map((v, i) => v - wanted[i])) > Number(filters.color_distance || 0)) return false
    }
    const text = [spool.filament_brand, spool.filament_name, spool.filament_material, spool.color_name, spool.vendor,
      spool.lot_number, spool.storage_location, spool.notes, spool.qr_code, ...(spool.tags || []).map(t => t.uid)].join(' ').toLowerCase()
    return terms.every(term => text.includes(term))
  })
}

export default function SpoolFilters({ spools, params, set }: {
  spools: Spool[]; params: URLSearchParams; set: (key: string, value: string) => void
}) {
  return <div className="flex flex-wrap gap-3 mb-4">
    {selectors.map(key => <label key={key} className="flex flex-col min-w-0 max-w-full text-sm">{label[key]}
      <select value={params.get(key) || ''} onChange={e => set(key, e.target.value)} className="max-w-48 truncate">
        <option value="">All</option>
        {key === 'sealed' || key === 'low_stock' ? <>
          <option value="true">Yes</option><option value="false">No</option>
        </> : [...new Set(spools.map(s => s[column[key]]).filter(Boolean))].sort().map(v =>
          <option key={v} value={v}>{key === 'material' ? materialLabel(v) : v}</option>)}
      </select>
    </label>)}
    <label className="flex items-center gap-1 text-sm">
      <input type="checkbox" checked={params.has('color')} onChange={e => set('color', e.target.checked ? '000000' : '')} />
      Filter by colour
    </label>
    {params.has('color') && <>
      <input aria-label="Choose colour" type="color" value={'#' + params.get('color').replace(/^#/, '')}
        onChange={e => set('color', e.target.value.slice(1))} />
      <label className="text-sm">Colour distance <input className="w-16" type="number" min={0} max={100}
        value={params.get('color_distance') || '0'}
        onChange={e => set('color_distance', String(Math.max(0, Math.min(100, Number(e.target.value)))))} /></label>
    </>}
  </div>
}
