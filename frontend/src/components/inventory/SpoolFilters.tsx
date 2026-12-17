import { useTranslation } from '../../contexts/I18nContext'
import type { Filament, Spool, SpoolListFilters } from '../../types'
import { materialLabel } from '../../utils/shared'

const dropdownKeys = ['material', 'brand', 'storage_location'] as const
const exactKeys = [...dropdownKeys, 'lot_number'] as const
const scalarKeys = ['sealed', 'low_stock', 'color', 'color_distance'] as const
const column = { material: 'filament_material', brand: 'filament_brand', storage_location: 'storage_location', lot_number: 'lot_number' } as const

export function readSpoolFilters(params: URLSearchParams): SpoolListFilters {
  const filters: SpoolListFilters = {}
  for (const key of exactKeys) {
    const values = params.getAll(key)
    if (values.length) filters[key] = values.length === 1 ? values[0] : values
  }
  for (const key of scalarKeys) {
    if (params.has(key)) filters[key] = params.get(key)
  }
  return filters
}

// CIE76 uses Euclidean distance in CIELAB (D65), as on the inventory API.
function lab(hex: string) {
  const rgb = hex.trim().replace(/^#+/, '')
  if (!/^[a-f0-9]{6}([a-f0-9]{2})?$/i.test(rgb)) return null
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
  const wanted = filters.color && /^#?[a-f0-9]{6}$/i.test(filters.color) && lab(filters.color)
  const library = new Map(filaments.map(f => [String(f.id).replace(/^lib_/, ''), f.color_hex]))
  const choices = exactKeys.flatMap(key => {
    const value = filters[key]
    if (value === undefined) return []
    return [{ field: column[key], values: new Set((Array.isArray(value) ? value : [value]).map(s => s.toLowerCase())) }]
  })
  return spools.filter(spool => {
    if (choices.some(({ field, values }) => !values.has((spool[field] || '').toLowerCase()))) return false
    if (filters.sealed && spool.sealed !== (filters.sealed === 'true')) return false
    if (filters.low_stock && !!spool.is_low_stock !== (filters.low_stock === 'true')) return false
    if (filters.color) {
      const color = lab(spool.color_hex || '') ?? lab(library.get(String(spool.filament_id)) || '')
      if (!color || !wanted || Math.hypot(...color.map((v, i) => v - wanted[i])) > Number(filters.color_distance || 0)) return false
    }
    const text = [spool.filament_brand, spool.filament_name, spool.filament_material, spool.color_name, spool.vendor,
      spool.lot_number, spool.storage_location, spool.notes, spool.qr_code, ...(spool.tags || []).map(t => t.uid)].join(' ').toLowerCase()
    return terms.every(term => text.includes(term))
  })
}

export default function SpoolFilters({ spools, params, set }: {
  spools: Spool[]; params: URLSearchParams; set: (key: string, value: string | string[]) => void
}) {
  const { t } = useTranslation()
  const label = { material: t('spools.material'), brand: t('spools.brand'), storage_location: t('spools.location'), sealed: t('spools.sealed'), low_stock: t('spools.low') }
  return <div className="flex flex-wrap gap-3 mb-4">
    {dropdownKeys.map(key => {
      const selected = params.getAll(key)
      const several = selected.length > 1
      const names = new Set(spools.map(s => s[column[key]]).filter(Boolean))
      for (const value of selected) if (value) names.add(value)
      // Prefix exact values so All and the empty filter remain distinct for any real name.
      return <label key={key} className="flex flex-col min-w-0 max-w-full text-sm">{label[key]}
        <select value={several ? 'several' : selected.length ? '=' + selected[0] : ''} className="max-w-48 truncate"
          onChange={e => set(key, e.target.value === '' ? [] : [e.target.value.slice(1)])}>
          <option value="">{t('spools.all')}</option>
          <option value="=">{t('spools.unset')}</option>
          {several && <option value="several" disabled>{t('spools.several', { count: selected.length })}</option>}
          {[...names].sort().map(value => <option key={value} value={'=' + value}>
            {key === 'material' ? materialLabel(value) : value}
          </option>)}
        </select>
      </label>
    })}
    {(['sealed', 'low_stock'] as const).map(key => <label key={key} className="flex flex-col min-w-0 max-w-full text-sm">{label[key]}
      <select value={params.get(key) || ''} onChange={e => set(key, e.target.value)} className="max-w-48 truncate">
        <option value="">{t('spools.all')}</option><option value="true">{t('common.yes')}</option><option value="false">{t('common.no')}</option>
      </select>
    </label>)}
    <label className="flex items-center gap-1 text-sm">
      <input type="checkbox" checked={params.has('color')} onChange={e => set('color', e.target.checked ? '000000' : '')} />
      {t('spools.filter_color')}
    </label>
    {params.has('color') && <>
      <input aria-label={t('spools.choose_color')} type="color" value={'#' + params.get('color').replace(/^#/, '')}
        onChange={e => set('color', e.target.value.slice(1))} />
      <label className="text-sm">{t('spools.distance')} <input className="w-16" type="number" min={0} max={100}
        value={params.get('color_distance') || '0'}
        onChange={e => set('color_distance', String(Math.max(0, Math.min(100, Number(e.target.value)))))} /></label>
    </>}
  </div>
}
